# cogs/academic/schedule.py

import discord
import validation
from discord.ext import commands
from components.pagination_view import PaginationView, ExamEmbedStrategy, ClassEmbedStrategy
from components.schedule_components import *
from components import kit
from validation import resolve_members
import re, datetime , os, asyncio
import requests
from bs4 import BeautifulSoup

from ocr import ThaiOCREngine
from ocr.class_schedule_parser import parse_classtime
from ocr.table_parser import parse_schedule_table
from kmutnb_api import KmutnbClient, current_thai_academic_year, guess_current_semester

MAX_OCR_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB
_IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
_VALID_SEMESTERS = {"1", "2", "3"}


def _is_image_attachment(attachment: discord.Attachment) -> bool:
    ctype = (attachment.content_type or "").lower()
    if ctype.startswith("image/"):
        return True
    filename = (attachment.filename or "").lower()
    return filename.endswith(_IMAGE_EXTENSIONS)


def _validate_year_semester(year: str | None, semester: str | None) -> tuple[str | None, str | None, str | None]:
    """Return (year, semester, error_message). Defaults are filled when omitted."""
    resolved_year = year.strip() if year is not None else str(current_thai_academic_year())
    resolved_semester = semester.strip() if semester is not None else guess_current_semester()

    if not resolved_year.isdigit() or len(resolved_year) != 4:
        return None, None, "รูปแบบปีการศึกษาไม่ถูกต้อง กรุณาระบุปี พ.ศ. 4 หลัก เช่น `2569`"
    year_num = int(resolved_year)
    if 2000 <= year_num <= 2150:
        return None, None, f"กรุณาระบุปีการศึกษาเป็น พ.ศ. เช่น `{year_num + 543}` (ไม่ใช่ ค.ศ. `{year_num}`)"
    if not (2500 <= year_num <= 2700):
        return None, None, f"ปีการศึกษา `{resolved_year}` ไม่อยู่ในช่วงที่รองรับ (เช่น `2569`)"

    if resolved_semester not in _VALID_SEMESTERS:
        return None, None, "ภาคการศึกษาต้องเป็น `1`, `2` หรือ `3` เท่านั้น"

    return resolved_year, resolved_semester, None


def _meetings_match_ocr(api_course, ocr_course) -> bool:
    """True when every (day, start, end) meeting OCR read from the screenshot appears in the API course."""
    api_meetings = parse_classtime(api_course.classtime)
    if not api_meetings or not ocr_course.meetings:
        return False
    api_slots = {(m.day_en, m.start_time, m.end_time) for m in api_meetings}
    ocr_slots = {(m.day_en, m.start_time, m.end_time) for m in ocr_course.meetings}
    return ocr_slots.issubset(api_slots)


def _match_api_course(cand, classes: list):
    """Pick the API CourseClass matching `cand`. When OCR already read the class day/time from the
    screenshot, refuse any API section whose day/time contradicts the screenshot (e.g. wrong term)."""
    if not classes:
        return None

    if cand.section:
        sec_norm = cand.section.lstrip("0")
        sec_match = next((c for c in classes if c.sectioncode.lstrip("0") == sec_norm), None)
        if sec_match is not None:
            if not cand.has_schedule or _meetings_match_ocr(sec_match, cand):
                return sec_match
            return None

    if cand.has_schedule:
        time_matches = [c for c in classes if _meetings_match_ocr(c, cand)]
        if len(time_matches) == 1:
            return time_matches[0]
        return None

    if len(classes) == 1:
        return classes[0]
    return None


def _alternate_semesters(guessed_semester: str) -> list[str]:
    if guessed_semester == "1":
        return ["2", "3"]
    if guessed_semester == "2":
        return ["1", "3"]
    return ["2", "1"]
# --------------------------------------------------
#Cog Logic
# --------------------------------------------------
class Schedule(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._ocr_engine = None
        self._ocr_lock = asyncio.Lock()
        self._kmutnb = KmutnbClient()

    async def cog_unload(self):
        await self._kmutnb.close()

    async def cog_command_error(self, ctx: commands.Context, error: commands.CommandError):
        original = getattr(error, "original", error)
        if isinstance(error, commands.CheckFailure):
            return
        if isinstance(error, commands.MissingRequiredAttachment):
            await ctx.send(
                embed=kit.warn(
                    "กรุณาแนบไฟล์รูปภาพ",
                    "แนบภาพตารางเรียนมากับข้อความนี้ หรือใช้ Slash Command `/addclassimage` แล้วเลือกไฟล์ภาพได้เลย",
                )
            )
            return
        if isinstance(error, (commands.MissingRequiredArgument, commands.BadArgument)):
            await ctx.send(embed=kit.error("พารามิเตอร์ไม่ถูกต้อง", str(error)))
            return

        cmd_name = ctx.command.qualified_name if ctx.command else "schedule"
        print(f"[SCHEDULE ERROR] command={cmd_name}: {type(original).__name__}: {original}", flush=True)
        try:
            await ctx.send(
                embed=kit.error("เกิดข้อผิดพลาด", "ไม่สามารถทำรายการได้ในขณะนี้ กรุณาลองใหม่อีกครั้ง")
            )
        except discord.HTTPException:
            pass

    async def _get_ocr_engine(self) -> ThaiOCREngine:
        # Loading the ONNX sessions is blocking CPU/file work and only needs to happen once;
        # run it off the event loop and cache it on first use of /addclassimage.
        if self._ocr_engine is None:
            async with self._ocr_lock:
                if self._ocr_engine is None:
                    loop = asyncio.get_running_loop()
                    self._ocr_engine = await loop.run_in_executor(None, ThaiOCREngine)
        return self._ocr_engine

    @property
    def db(self):
        return self.bot.db.schedules

    @property
    def examdb(self):
        return self.bot.db.students

    @discord.app_commands.command(
    name="addstdid",
    description="Add student ID to fetch exam schedule"
    )
    async def add_std_id(
        self,
        interaction: discord.Interaction,
        std_id: str
    ):
        if self.examdb is None:
            return await interaction.response.send_message(
                "❌ DB Error",
                ephemeral=True
            )
        std_id = (std_id or "").strip()
        if not std_id:
            return await interaction.response.send_message(
                "❌ กรุณาใส่รหัสนักศึกษา",
                ephemeral=True
            )
        user = interaction.user
        user_id = user.id
        try:
            if await self.examdb.get(user_id) is not None:
                return await interaction.response.send_message(
                    f"รหัสนักศึกษาของ `{user.display_name}` ถูกเพิ่มไว้แล้ว",
                    ephemeral=True
                )
            await self.examdb.set(user_id, std_id)
        except Exception as e:
            print(f"[SCHEDULE ERROR] addstdid: {type(e).__name__}: {e}", flush=True)
            return await interaction.response.send_message(
                embed=kit.error("บันทึกไม่สำเร็จ", "ไม่สามารถเชื่อมต่อฐานข้อมูลได้ กรุณาลองใหม่อีกครั้ง"),
                ephemeral=True,
            )
        await interaction.response.send_message(
            f"✅ เพิ่มรหัสนักศึกษา `{std_id}` เรียบร้อยแล้ว",
            ephemeral=True
        )
    @discord.app_commands.command(
            name="edit_stdid",
            description="Edit student ID to fetch exam schedule"
    )
    async def edit_std_id(
        self,
        interaction: discord.Interaction,
        std_id: str
    ):
        if self.examdb is None:
            return await interaction.response.send_message(
                "❌ DB Error",
                ephemeral=True
            )
        std_id = (std_id or "").strip()
        if not std_id:
            return await interaction.response.send_message(
                "❌ กรุณาใส่รหัสนักศึกษา",
                ephemeral=True
            )
        user = interaction.user
        user_id = user.id
        try:
            if await self.examdb.get(user_id) is None:
                return await interaction.response.send_message(
                    f"❌ รหัสนักศึกษาของ `{user.display_name}` ยังไม่มีในระบบ กรุณาใช้คำสั่ง `/addstdid` ก่อน",
                    ephemeral=True
                )
            await self.examdb.set(user_id, std_id)
        except Exception as e:
            print(f"[SCHEDULE ERROR] edit_stdid: {type(e).__name__}: {e}", flush=True)
            return await interaction.response.send_message(
                embed=kit.error("บันทึกไม่สำเร็จ", "ไม่สามารถเชื่อมต่อฐานข้อมูลได้ กรุณาลองใหม่อีกครั้ง"),
                ephemeral=True,
            )
        await interaction.response.send_message(
            f"✅ แก้ไขรหัสนักศึกษาเป็น `{std_id}` เรียบร้อยแล้ว",
            ephemeral=True
        )

    @commands.command(name="examschedule", aliases=["ex", "exam"])
    @validation.guild_only()
    async def exam_schedule(self, ctx: commands.Context, user_handler: discord.Member | str = None):
        if self.examdb is None: return await ctx.send(embed=kit.error(description="DB Error"))
        
        user = ctx.author

        if user_handler:
            if isinstance(user_handler, (discord.Member, discord.User)):
                user = user_handler
            else:
                resolved = await resolve_members(ctx, user_handler)
                if resolved: user = resolved[0]

        std_id = await self.examdb.get(user.id)

        if not std_id:
            return await ctx.send(f"🤔 {user.display_name} ยังไม่มีตารางสอบนะ!")

        # Scrape Data
        msg = await ctx.send("🔄 กำลังดึงข้อมูลจาก REG...")
        try:
            url = os.getenv("API_ENDPOINT","")
            if url == "":
                return await msg.edit(content="API Endpoint not found")

            params = {"IDcard": std_id}
            
            r = await self.bot.loop.run_in_executor(None, lambda: requests.get(url, params=params, timeout=5))
            r.encoding = "utf-8"
            soup = BeautifulSoup(r.text, "html.parser")
            rows = soup.find_all("tr")
            
            if not rows:
                return await msg.edit(content="🤔 ไม่พบข้อมูลตารางสอบในระบบ")

            data_rows = []
            for tr in rows:
                cols = [td.get_text(strip=True) for td in tr.find_all(['td', 'th'])]
                if cols: data_rows.append(cols)

            if not data_rows:
                return await msg.edit(content="🤔 ตารางเปล่า")

            headers = data_rows[0]
            exam_entries = data_rows[1:] 
            strategy = ExamEmbedStrategy(headers=headers)
            view = PaginationView(data=exam_entries,
                                  strategy=strategy, 
                                  user=user,
                                  invoke=ctx.author,
                                  sep=2)
            
            await msg.delete()
            view.message = await ctx.send(embed=view.get_current_embed(), view=view)

        except Exception as e:
            await msg.edit(content=f"⚠️ เกิดข้อผิดพลาด: ||{e}||")
        
    @commands.command(name="addclass", 
                      aliases=["asch", "ac"],
                      help="Add subject data to user's database")
    @validation.guild_only()
    async def add_class_interactive(self, ctx: commands.Context):
        if self.db is None: return await ctx.send(embed=kit.error(description="DB Error"))
        
        selector=DaySelect(self.db)
        view = AddClassView(author=ctx.author, db_collection=self.db, Selector=selector)
        await kit.send_view(ctx, view, embed=kit.info("เพิ่มวิชา", "เลือกวันเรียนที่จะเพิ่มวิชา 👇"))

    @commands.command(name="editclass",
                      aliases=["ec","esch"],
                      help="Edit the subject information")
    @validation.guild_only()
    async def edit_class_info(self,ctx :commands.Context):
        if self.db is None:
            return await ctx.send(embed=kit.error(description="DB Error"))
        option = await generate_options(self.db, ctx.guild.id, ctx.author.id)
        if not option:
            return await ctx.send("🤔 คุณยังไม่มีตารางเรียนให้แก้ไข")
        selector = editSubjectSelect(self.db, ctx.author, option[:25])
        view = AddClassView(author=ctx.author, db_collection=self.db, Selector=selector)
        await kit.send_view(ctx, view, embed=kit.info("แก้ไขวิชา", "เลือกวิชาที่ต้องการแก้ไข 👇"))
        
    @commands.command(
            name="myschedule", 
            aliases=["msch", "mc"],
            help="Show the subjects list of provided user if none show self"
            )
    @validation.guild_only()
    async def my_schedule(self, ctx: commands.Context, user_handler: discord.Member | str = None, *params: str):

        if self.db is None: return await ctx.send(embed=kit.error(description="DB Error"))
    
        user = ctx.author
        if user_handler:
            if isinstance(user_handler, (discord.Member, discord.User)):
                user = user_handler
            elif not params and (':' in user_handler or '=' in user_handler):
                params = (user_handler,) + params
            else:
                resolved = await resolve_members(ctx, user_handler)
                if resolved: user = resolved[0]

        doc = await get_user_schedule(self.db, ctx.guild.id, user.id)
        if not doc:
            return await ctx.send(f"🤔 {user.display_name} ยังไม่มีตารางเรียนนะ! ลองใช้ `addclass` ดูสิ")

        active_days = []
        for day_th, day_en in DAY_TH_TO_EN.items():
            subjects = doc.get(day_en, [])
            if subjects:
                active_days.append((f"{day_th} ({day_en})", subjects))

        if not active_days:
            return await ctx.send("🤔 ตารางเรียนว่างเปล่า")
        strategy = ClassEmbedStrategy()
        view = PaginationView(data=active_days, 
                              strategy=strategy, 
                              user=user,
                              invoke=ctx.author,
                              sep=3)
        view.message = await ctx.send(embed=view.get_current_embed(), view=view)

    @commands.command(name="delclass", 
                      aliases=["delsch", "dc"],
                      help="Delete subject from user's database" 
                      )
    @validation.guild_only()
    async def delete_class(self, ctx: commands.Context):
        if self.db is None: return await ctx.send(embed=kit.error(description="DB Error"))
        doc = await get_user_schedule(self.db,ctx.guild.id, ctx.author.id)
        if not doc:
            await ctx.send("🤔 คุณยังไม่มีตารางเรียน")
            return

        options = await generate_options(self.db, ctx.guild.id, ctx.author.id)

        if not options:
            await ctx.send("🤔 ตารางเรียนว่างเปล่า")
            return

        selector = delSubjectSelect(self.db, ctx.author, options[:25])
        view = DelClassView(author=ctx.author, db_collection=self.db, selector=selector)
        desc = "เลือกรายวิชาที่ต้องการจะลบ หรือกด **ลบวิชาทั้งหมด** 👇"
        if len(options) > 25:
            desc += f"\n(แสดง 25 จาก {len(options)} คาบ — สามารถกดลบวิชาทั้งหมดได้)"

        await kit.send_view(ctx, view, embed=kit.info("ลบวิชา", desc))

    @commands.hybrid_command(
        name="addclassimage",
        aliases=["aci", "ocrclass"],
        help="อ่านรหัสวิชาจากภาพ (ตารางเรียน/ผลค้นหา) แล้วเพิ่มเข้าตารางให้ หลังให้คุณยืนยัน",
    )
    @validation.guild_only()
    @discord.app_commands.describe(
        image="ภาพหน้าจอตารางเรียนหรือผลค้นหาวิชา (เช่นจาก kmutnb-planner)",
        year="ปีการศึกษา พ.ศ. เช่น 2569 (ค่าเริ่มต้น: ปีปัจจุบัน)",
        semester="ภาคการศึกษา 1, 2 หรือ 3 (ค่าเริ่มต้น: เดาจากวันนี้ ตรวจสอบให้ตรงกับภาพ)",
    )
    async def add_class_image(
        self,
        ctx: commands.Context,
        image: discord.Attachment,
        year: str = None,
        semester: str = None,
    ):
        if self.db is None:
            return await ctx.send(embed=kit.error(description="DB Error"))
        if not _is_image_attachment(image):
            return await ctx.send(
                embed=kit.error("ไฟล์ไม่รองรับ", "กรุณาแนบไฟล์ภาพ (PNG, JPG, WEBP หรือ BMP) มาด้วย"),
                ephemeral=True,
            )
        if image.size == 0:
            return await ctx.send(embed=kit.error("ไฟล์ว่างเปล่า", "ไม่สามารถอ่านไฟล์ภาพขนาด 0 byte ได้"), ephemeral=True)
        if image.size > MAX_OCR_IMAGE_BYTES:
            max_mb = MAX_OCR_IMAGE_BYTES // (1024 * 1024)
            return await ctx.send(
                embed=kit.error("ไฟล์ใหญ่เกินไป", f"รองรับขนาดภาพไม่เกิน {max_mb} MB กรุณาย่อขนาดภาพแล้วลองใหม่"),
                ephemeral=True,
            )

        semester_was_guessed = semester is None
        year, semester, validation_err = _validate_year_semester(year, semester)
        if validation_err:
            return await ctx.send(embed=kit.error("พารามิเตอร์ไม่ถูกต้อง", validation_err), ephemeral=True)

        await ctx.defer()

        try:
            image_bytes = await image.read()
        except (discord.HTTPException, asyncio.TimeoutError) as e:
            print(f"[OCR] Failed downloading attachment: {type(e).__name__}: {e}", flush=True)
            return await ctx.send(embed=kit.error("ดาวน์โหลดภาพไม่สำเร็จ", "ไม่สามารถดึงไฟล์ภาพจาก Discord ได้ กรุณาลองส่งใหม่"))

        try:
            engine = await self._get_ocr_engine()
            loop = asyncio.get_running_loop()
            lines = await loop.run_in_executor(None, engine.read_bytes, image_bytes, 1920)
        except Exception as e:
            print(f"[OCR] Inference failed: {type(e).__name__}: {e}", flush=True)
            return await ctx.send(embed=kit.warn("อ่านภาพไม่สำเร็จ", f"เกิดข้อผิดพลาดขณะอ่านภาพ: `{type(e).__name__}`"))

        print(
            f"[OCR] /addclassimage by {ctx.author} ({ctx.author.id}) "
            f"file={image.filename!r} -> {len(lines)} raw line(s):",
            flush=True,
        )
        for idx, ln in enumerate(lines):
            tl = ln.box[0] if ln.box else (0, 0)
            br = ln.box[2] if len(ln.box) >= 3 else tl
            print(
                f"  [OCR {idx:02d}] conf={ln.confidence:.3f} "
                f"box=({tl[0]},{tl[1]})..({br[0]},{br[1]}) text={ln.text!r}",
                flush=True,
            )

        candidates = parse_schedule_table(lines)
        print(f"[OCR] Parsed {len(candidates)} course(s):", flush=True)
        for cand in candidates:
            meetings_str = ", ".join(
                f"{m.section or cand.section_label} {m.day_abbr} {m.start_time}-{m.end_time} ({m.room})"
                for m in cand.meetings
            ) or "none"
            print(
                f"  [OCR PARSED] code={cand.course_code} sec={cand.section} "
                f"th={cand.name_th!r} en={cand.name_en!r} prof={cand.professor!r} "
                f"meetings=[{meetings_str}]",
                flush=True,
            )

        if not candidates:
            return await ctx.send(
                "🤔 ไม่พบรหัสวิชา (เลข 9 หลัก) ในภาพนี้ ลองส่งภาพที่ชัดกว่านี้ หรือใช้ `/addclass` กรอกเอง"
            )

        async def _fetch_term(term_year: str, term_sem: str):
            results: list[list | None] = []
            failed = False
            for cand in candidates:
                if failed:
                    results.append(None)
                    continue
                try:
                    classes = await self._kmutnb.fetch_courses_by_code(term_year, term_sem, cand.course_code)
                    results.append(classes)
                except Exception as e:
                    failed = True
                    print(
                        f"[OCR] KMUTNB API unavailable ({type(e).__name__}: {e}) "
                        "— using OCR-parsed schedule when available",
                        flush=True,
                    )
                    results.append(None)
            return results, failed

        def _score_term(results: list[list | None]) -> int:
            score = 0
            for cand, classes in zip(candidates, results):
                if cand.has_schedule and classes and _match_api_course(cand, classes) is not None:
                    score += 1
            return score

        api_results, api_failed = await _fetch_term(year, semester)
        scheduled_total = sum(1 for c in candidates if c.has_schedule)

        if semester_was_guessed and not api_failed and scheduled_total > 0:
            best_score = _score_term(api_results)
            if best_score < scheduled_total:
                for alt_sem in _alternate_semesters(semester):
                    alt_results, alt_failed = await _fetch_term(year, alt_sem)
                    if alt_failed:
                        break
                    alt_score = _score_term(alt_results)
                    if alt_score > best_score:
                        print(
                            f"[OCR] Auto-switched term {year}/{semester} ({best_score}/{scheduled_total}) "
                            f"-> {year}/{alt_sem} ({alt_score}/{scheduled_total})",
                            flush=True,
                        )
                        semester = alt_sem
                        api_results = alt_results
                        best_score = alt_score
                        if best_score == scheduled_total:
                            break

        resolved, ambiguous, not_found, api_unreachable = [], [], [], []
        for cand, classes in zip(candidates, api_results):
            if api_failed or classes is None:
                if cand.has_schedule:
                    resolved.append(ResolvedCourse(cand.to_course_class(), cand.source_text, from_ocr=True))
                else:
                    api_unreachable.append(cand)
                continue

            chosen_api = _match_api_course(cand, classes)
            if chosen_api is not None:
                if not chosen_api.classinstructorname and cand.professor:
                    chosen_api.classinstructorname = cand.professor
                if parse_classtime(chosen_api.classtime):
                    resolved.append(ResolvedCourse(chosen_api, cand.source_text))
                elif cand.has_schedule:
                    chosen_api.classtime = cand.to_course_class().classtime
                    resolved.append(ResolvedCourse(chosen_api, cand.source_text, from_ocr=True))
                else:
                    api_unreachable.append(cand)
            elif cand.has_schedule:
                # API had no section matching the screenshot's day/time (e.g. different term):
                # keep the screenshot's schedule instead of overwriting it with wrong-term data.
                resolved.append(ResolvedCourse(cand.to_course_class(), cand.source_text, from_ocr=True))
            elif classes:
                ambiguous.append(AmbiguousCourse(cand.course_code, classes, cand.source_text))
            else:
                not_found.append(cand.course_code)

        if resolved or ambiguous:
            embed = build_ocr_review_embed(resolved, ambiguous, not_found, unmatched_text=False)
            view = OcrReviewView(ctx.author, self.db, resolved, ambiguous, not_found)
            view.message = await ctx.send(embed=embed, view=view)
        elif not_found and not api_unreachable:
            return await ctx.send(
                f"🤔 เจอรหัสวิชาในภาพ แต่หาในเทอม {year}/{semester} ไม่เจอเลย: {', '.join(not_found)}\n"
                "ลองระบุ `year`/`semester` ให้ตรงกับภาพ"
            )

        if api_unreachable:
            codes = ", ".join(c.course_code for c in api_unreachable)
            content = (
                f"⚠️ เชื่อมต่อฐานข้อมูลวิชา (reg.kmutnb.ac.th) ไม่สำเร็จ และอ่านวัน/เวลาจากภาพไม่ครบสำหรับ: {codes}\n"
                "กรุณาเลือกวันเรียนของแต่ละวิชาด้านล่าง แล้วกรอกข้อมูลที่เหลือ:"
            )
            # A view holds at most 4 Selects + 1 CloseButton (5 action rows).
            for i in range(0, len(api_unreachable), 4):
                fallback_view = OcrFallbackView(ctx.author, self.db, api_unreachable[i:i + 4])
                await kit.send_view(ctx, fallback_view, content=content if i == 0 else "⬇️ ต่อ:")

async def setup(bot):
    await bot.add_cog(Schedule(bot))
