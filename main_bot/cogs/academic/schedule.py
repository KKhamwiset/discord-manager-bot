# cogs/academic/schedule.py

import discord
import validation
from discord.ext import commands
from components.pagination_view import PaginationView, ExamEmbedStrategy, ClassEmbedStrategy
from components.schedule_components import *
from validation import resolve_members
import re, datetime , os, asyncio
import requests
from bs4 import BeautifulSoup

from ocr import ThaiOCREngine
from ocr.code_extractor import extract_candidates
from kmutnb_api import KmutnbClient, current_thai_academic_year, guess_current_semester
# --------------------------------------------------
#Cog Logic
# --------------------------------------------------
class Schedule(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._ocr_engine = None
        self._ocr_lock = asyncio.Lock()
        self._kmutnb = KmutnbClient()
        try:
            if self.db is not None:
                print("✅ Schedule Cog connection, OK.")
        except Exception as e:
            print(f"❌ Schedule Cog connection failed: {e}")

    async def cog_unload(self):
        await self._kmutnb.close()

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
        return self.bot.db["schedules"]

    @property
    def examdb(self):
        return self.bot.db["std_id"]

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
        if not std_id:
            return await interaction.response.send_message(
                "❌ กรุณาใส่รหัสนักศึกษา",
                ephemeral=True
            )
        user = interaction.user
        user_id = user.id
        doc = await self.examdb.find_one({"user_id": user_id})
        if doc and doc.get("std_id") is not None:
            return await interaction.response.send_message(
                f"รหัสนักศึกษาของ `{user.display_name}` ถูกเพิ่มไว้แล้ว",
                ephemeral=True
            )
        
        await self.examdb.update_one(
            {"user_id": user_id},
            {"$set": {"std_id": std_id}},
            upsert=True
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
        if not std_id:
            return await interaction.response.send_message(
                "❌ กรุณาใส่รหัสนักศึกษา",
                ephemeral=True
            )
        user = interaction.user
        user_id = user.id
        doc = await self.examdb.find_one({"user_id": user_id})
        if not doc or doc.get("std_id") is None:
            return await interaction.response.send_message(
                f"❌ รหัสนักศึกษาของ `{user.display_name}` ยังไม่มีในระบบ กรุณาใช้คำสั่ง `/addstdid` ก่อน",
                ephemeral=True
            )
        
        await self.examdb.update_one(
            {"user_id": user_id},
            {"$set": {"std_id": std_id}},
            upsert=True
        )
        await interaction.response.send_message(
            f"✅ แก้ไขรหัสนักศึกษาเป็น `{std_id}` เรียบร้อยแล้ว",
            ephemeral=True
        )

    @commands.command(name="examschedule", aliases=["ex", "exam"])
    @validation.guild_only()
    async def exam_schedule(self, ctx: commands.Context, user_handler: discord.Member | str = None):
        if self.examdb is None: return await ctx.send("❌ DB Error")
        
        user = ctx.author

        if user_handler:
            if isinstance(user_handler, (discord.Member, discord.User)):
                user = user_handler
            else:
                resolved = await resolve_members(ctx, user_handler)
                if resolved: user = resolved[0]

        main_cursor = await self.examdb.find_one({
            "guild_id": str(ctx.guild.id)
        })

        if main_cursor is None: 
            return await ctx.send("DB Error")
        
        doc = next((
            (item for item in main_cursor.get("member_id", []) if item["user_id"] == user.id)
        ), None)

        if not doc:
            return await ctx.send(f"🤔 {user.display_name} ยังไม่มีตารางสอบนะ!")

        # Scrape Data
        msg = await ctx.send("🔄 กำลังดึงข้อมูลจาก REG...")
        try:
            url = os.getenv("API_ENDPOINT","")
            if url == "":
                return await msg.edit(content="API Endpoint not found")

            params = {"IDcard": doc.get("std_id", "")}
            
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
        if self.db is None: return await ctx.send("❌ DB Error")
        
        selector=DaySelect(self.db)
        view = AddClassView(author=ctx.author, db_collection=self.db, Selector=selector)
        await ctx.send("เลือกวันเรียนเพื่อเพิ่มวิชา 👇", view=view)

    @commands.command(name="editclass",
                      aliases=["ec","esch"],
                      help="Edit the subject information")
    @validation.guild_only()
    async def edit_class_info(self,ctx :commands.Context):
        if self.db is None:
            return await ctx.send("❌ DB Error")
        option = await generate_options(self.db,ctx.guild.id, ctx.author.id)
        selector=editSubjectSelect(self.db,ctx.author,option)
        view = AddClassView(author=ctx.author,db_collection=self.db,Selector=selector)
        await ctx.send("เลือกวิชาที่ต้องการแก้ไข 👇", view=view)
        
    @commands.command(
            name="myschedule", 
            aliases=["msch", "mc"],
            help="Show the subjects list of provided user if none show self"
            )
    @validation.guild_only()
    async def my_schedule(self, ctx: commands.Context, user_handler: discord.Member | str = None, *params: str):

        if self.db is None: return await ctx.send("❌ DB Error")
    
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
        if self.db is None: return await ctx.send("❌ DB Error")
        doc = await get_user_schedule(self.db,ctx.guild.id, ctx.author.id)
        if not doc:
            await ctx.send("🤔 คุณยังไม่มีตารางเรียน")
            return

        options = await generate_options(self.db, ctx.guild.id, ctx.author.id)

        if not options:
            await ctx.send("🤔 ตารางเรียนว่างเปล่า")
            return

        selector = delSubjectSelect(self.db, ctx.author, options[:25])
        view = AddClassView(author=ctx.author, db_collection=self.db, Selector=selector)

        await ctx.send("เลือกรายวิชาที่ต้องการจะลบ 👇", view=view)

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
            return await ctx.send("❌ DB Error")
        if not (image.content_type or "").startswith("image/"):
            return await ctx.send("❌ กรุณาแนบไฟล์ภาพ (PNG/JPG) มาด้วย", ephemeral=True)

        await ctx.defer()
        year = year or str(current_thai_academic_year())
        semester = semester or guess_current_semester()

        image_bytes = await image.read()
        try:
            engine = await self._get_ocr_engine()
            loop = asyncio.get_running_loop()
            lines = await loop.run_in_executor(None, engine.read_bytes, image_bytes)
        except Exception as e:
            return await ctx.send(f"⚠️ อ่านภาพไม่สำเร็จ: {e}")

        candidates = extract_candidates(lines)
        if not candidates:
            return await ctx.send(
                "🤔 ไม่พบรหัสวิชา (เลข 9 หลัก) ในภาพนี้ ลองส่งภาพที่ชัดกว่านี้ หรือใช้ `/addclass` กรอกเอง"
            )

        resolved, ambiguous, not_found, api_unreachable = [], [], [], []
        for cand in candidates:
            try:
                classes = await self._kmutnb.fetch_courses_by_code(year, semester, cand.course_code)
            except Exception:
                # Don't abort the whole command over one failed lookup -- fall back to manual
                # entry (OCR still pre-fills the subject field) for this course and keep going,
                # in case it's just this one request rather than the API being unreachable.
                api_unreachable.append(cand)
                continue
            if not classes:
                not_found.append(cand.course_code)
                continue

            match = None
            if cand.section:
                match = next(
                    (c for c in classes if c.sectioncode.lstrip("0") == cand.section.lstrip("0")),
                    None,
                )
            if match:
                resolved.append(ResolvedCourse(match, cand.source_text))
            elif len(classes) == 1:
                resolved.append(ResolvedCourse(classes[0], cand.source_text))
            else:
                ambiguous.append(AmbiguousCourse(cand.course_code, classes, cand.source_text))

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
                f"⚠️ เชื่อมต่อฐานข้อมูลวิชา (reg.kmutnb.ac.th) ไม่สำเร็จสำหรับ: {codes}\n"
                "อ่านรหัสวิชาได้แล้ว แต่ต้องกรอกวัน/เวลา/ห้องเองด้านล่าง (เลือกวันเรียนของแต่ละวิชา แล้วกรอกฟอร์มที่เปิดขึ้น):"
            )
            # A view holds at most 5 Selects, so send one message per 5 courses.
            for i in range(0, len(api_unreachable), 5):
                fallback_view = OcrFallbackView(ctx.author, self.db, api_unreachable[i:i + 5])
                await ctx.send(content if i == 0 else "⬇️ ต่อ:", view=fallback_view)

async def setup(bot):
    await bot.add_cog(Schedule(bot))
