import discord, re, asyncio
from discord import ui

from kmutnb_api import CourseClass
from ocr.class_schedule_parser import parse_classtime, format_instructors

# --- Configuration ---
DAY_ALIASES = {
    "mon": ["monday", "mon", "m"],
    "tue": ["tuesday", "tue", "t"],
    "wed": ["wednesday", "wed", "w"],
    "thu": ["thursday", "thu", "th"],
    "fri": ["friday", "fri", "f"],
    "sat": ["saturday", "sat", "s"],
    "sun": ["sunday", "sun", "su"],
}
DAYS_TH_EN = [
    ("จันทร์", "Mon"),
    ("อังคาร", "Tue"),
    ("พุธ", "Wed"),
    ("พฤหัสบดี", "Thu"),
    ("ศุกร์", "Fri"),
    ("เสาร์", "Sat"),
    ("อาทิตย์", "Sun"),
]
DAYS_ORDER_TH = [d[0] for d in DAYS_TH_EN]
DAY_TH_TO_EN = {th: en for th, en in DAYS_TH_EN}
DAY_EN_TO_TH = {en: th for th, en in DAYS_TH_EN}
DAY_TH_LOWER_TO_EN = {th.lower(): en for th, en in DAYS_TH_EN}
DAY_LOWER_TH_TO_TH = {th.lower(): th for th, en in DAYS_TH_EN}

async def _validate_time_room(interaction: discord.Interaction, time: str, room: str) -> tuple[str, str] | None:
    time_pattern = r"^([0-1]?\d|2[0-3]):([0-5]\d)\s*-\s*([0-1]?\d|2[0-3]):([0-5]\d)$"
    if not re.match(time_pattern, time):
        await interaction.response.send_message(
            "❌ **รูปแบบเวลาไม่ถูกต้อง**\nกรุณาใช้รูปแบบ `HH:MM-HH:MM` (เช่น 09:00-12:00)", 
            ephemeral=True
        )
        return None

    room_final = "ไม่ระบุ"
    if room and room != "ไม่ระบุ":
        room_pattern = r"(^\d{0,2}-\d{3,5}(/\d)?$)|^-$"
        if not re.match(room_pattern, room):
            await interaction.response.send_message(
                "❌ **รหัสห้องไม่ถูกต้อง**\nกรุณาใช้รูปแบบเช่น `72-405`(ตัวเลข 0-2 หลัก - ตัวเลข 3-5 หลัก)\nหรือ - หากไม่มีห้องเรียน",
                ephemeral=True
            )
            return None
        room_final = room
        
    return time, room_final


async def get_user_schedule(db_collection, guild_id: int, user_id: int):
        # Schedules are stored as one flat {user_id, Mon: [...], Tue: [...], ...} document per
        # user -- this is what AddClassModal/EditInfoModal/ConfirmView actually write (via
        # update_one({"user_id": ...}, ...)), and what generate_options()/ClassEmbedStrategy
        # already expect to read. `guild_id` is kept in the signature for the existing call
        # sites but schedules are not scoped per-guild.
        return await db_collection.find_one({"user_id": user_id})

async def generate_options(db, guild_id, user_id):
    doc = await get_user_schedule(db, guild_id, user_id)
    if not doc:
        return []

    options = []
    for date_key, subjects_list in doc.items():
        if date_key in ["_id", "user_id"] or not subjects_list: continue
        
        day_th = DAY_EN_TO_TH.get(date_key, date_key)
        
        for sub in subjects_list:
            name = sub.get("name")
            room = sub.get("room", "ไม่ระบุ")
            value_id = f"{date_key}-{name}"
            
            options.append(discord.SelectOption(
                label=name[:100], 
                description=f"{day_th} - ห้อง {room}",
                value=value_id[:100],
                emoji="📚"
            ))
    return options

async def _regenerate_view(db_collection, user, original_msg, SelectorClass):
    new_options = await generate_options(db_collection, user.guild.id, user.id)

    if new_options:
        new_selector = SelectorClass(db_collection, user, options=new_options[:25]) 
        new_view = AddClassView(user, db_collection, new_selector)
        await original_msg.edit(view=new_view)
    else:
        await original_msg.edit(content="✅ คุณจัดการวิชาเรียนหมดแล้ว!", view=None)

class EditInfoModal(ui.Modal,title="แก้ไขข้อมูลรายวิชา"):
    
    def __init__(self,db_collection,time_,subject_,room_,date_,prof_,original_msg):
        super().__init__()
        self.db_collection = db_collection
        self.time = time_
        self.subject = subject_ 
        self.room = room_
        self.date = date_
        self.prof = prof_
        self.original_msg = original_msg

        time_input = ui.TextInput(
            label="ช่วงเวลา (เช่น 09:00-12:00)", 
            placeholder="09:00-12:00", 
            required=True,
            max_length=20,
            default=self.time
        )
        subject_input = ui.TextInput(
            label="ชื่อวิชา หรือ รหัสวิชา", 
            placeholder="GEN101 General Physics", 
            required=True,
            max_length=100,
            default=self.subject
        )
        room_input = ui.TextInput(
            label="ห้องเรียน (หากไม่มีให้ใส่ -)", 
            placeholder="72-405", 
            required=True,
            max_length=50,
            default=self.room
        )
        prof_input = ui.TextInput(
            label="อาจารย์ (หากไม่มีให้ใส่ -)", 
            placeholder="Prof. John Doe", 
            required=True,
            max_length=50,
            default=self.prof
        )
        
        self.time_input = time_input
        self.subject_input = subject_input
        self.room_input = room_input
        self.prof_input = prof_input

        self.add_item(self.time_input)
        self.add_item(self.subject_input)
        self.add_item(self.room_input)
        self.add_item(self.prof_input)

    async def on_submit(self, interaction: discord.Interaction):
        time = self.time_input.value.strip()
        subject_raw = self.subject_input.value
        subject = re.sub(r"\s+", " ", subject_raw.strip())
        room = self.room_input.value.strip()

        validation_result = await _validate_time_room(interaction, time, room)
        if validation_result is None:
            return
        time, room_final = validation_result

        prof = self.prof_input.value.strip()

        filter_ = {
            "user_id" : interaction.user.id,
            f"{self.date}.name" : self.subject 
        }
        update_operation = {
            "$set": {
                f"{self.date}.$.name": subject,
                f"{self.date}.$.time": time,
                f"{self.date}.$.room": room_final,
                f"{self.date}.$.professor": prof
            }
        }
        
        await self.db_collection.update_one(filter_, update_operation)

        await interaction.response.send_message(
            f"✅ แก้ไขวิชา **{subject}** \n🗓️ วัน**{DAY_EN_TO_TH.get(self.date)}** เวลา `{time}` ห้อง `{room_final}` \nอาจารย์ `{prof}`",
            ephemeral=True
        )
        await _regenerate_view(self.db_collection, interaction.user, self.original_msg, editSubjectSelect)
    


class AddClassModal(ui.Modal, title="เพิ่มวิชาในตารางเรียน"):
    def __init__(self, db_collection, selected_day_th: str, prefill_subject: str = ""):
        super().__init__()
        self.db_collection = db_collection
        self.selected_day_th = selected_day_th

        self.time_input = ui.TextInput(
            label="ช่วงเวลา (เช่น 09:00-12:00)",
            placeholder="09:00-12:00",
            required=True,
            max_length=20,
        )
        self.subject_input = ui.TextInput(
            label="ชื่อวิชา หรือ รหัสวิชา",
            placeholder="GEN101 General Physics",
            required=True,
            max_length=100,
            default=prefill_subject or None,
        )
        self.room_input = ui.TextInput(
            label="ห้องเรียน (หากไม่มีให้ใส่ -)",
            placeholder="72-405",
            required=True,
            max_length=50,
        )
        self.prof_input = ui.TextInput(
            label="อาจารย์ (หากไม่มีให้ใส่ -)",
            placeholder="Prof. John Doe",
            required=True,
            max_length=50,
        )
        for item in (self.time_input, self.subject_input, self.room_input, self.prof_input):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction):
        day_en = DAY_TH_TO_EN.get(self.selected_day_th)
        if not day_en:
            await interaction.response.send_message("❌ เกิดข้อผิดพลาดเกี่ยวกับวัน", ephemeral=True)
            return

        time = self.time_input.value.strip()
        subject_raw = self.subject_input.value
        subject = re.sub(r"\s+", " ", subject_raw.strip())
        room = self.room_input.value.strip()
        prof = self.prof_input.value.strip()

        validation_result = await _validate_time_room(interaction, time, room)
        if validation_result is None:
            return
        time, room_final = validation_result
        
        new_class = {
            "name": subject,
            "time": time,
            "room": room_final,
            "professor" : prof
        }

        await self.db_collection.update_one(
            {"user_id": interaction.user.id},
            {"$push": {day_en: new_class}},
            upsert=True
        )

        await interaction.response.send_message(
            f"✅ บันทึกวิชา **{subject}** \n🗓️ วัน**{self.selected_day_th}** เวลา `{time}` ห้อง `{room_final}` \nอาจารย์ `{prof}`",
            ephemeral=True
        )

# --- Select Components Base & Classes ---
class BaseSubjectSelect(ui.Select):
    def __init__(self, db, author: discord.Member, options, placeholder: str):
        self.db_collection = db
        self.author = author
        super().__init__(
            placeholder=placeholder,
            min_values=1, max_values=1, options=options
        )

    async def _find_subject_data(self, selected_value: str):
        doc = await get_user_schedule(self.db_collection, self.author.guild.id, self.author.id)
        if not doc:
            return None, None, None, None , None
        try:
            day_key, subject_name_query = selected_value.split('-', 1)
        except ValueError:
            return None, None, None, None , None
        
        subjects = doc.get(day_key, [])
        for sub in subjects:
            if sub.get("name", "").strip() == subject_name_query.strip():
                return (
                    sub.get("name"),
                    day_key,
                    sub.get("time", "00:00"),
                    sub.get("room", "ไม่ระบุ"),
                    sub.get("professor", "ไม่ระบุ")
                )
                
        return None, None, None, None , None

class DaySelect(ui.Select):
    def __init__(self, db):
        self.db_collection = db
        options = [
            discord.SelectOption(label=f"{th}", value=th, emoji="🗓️")
            for th, en in DAYS_TH_EN
        ]
        super().__init__(
            placeholder="เลือกวันที่จะเรียน...",
            min_values=1, max_values=1, options=options
        )

    async def callback(self, interaction: discord.Interaction):
        selected_day_th = self.values[0]
        modal = AddClassModal(self.db_collection, selected_day_th)
        await interaction.response.send_modal(modal)
        await asyncio.sleep(0.5)
        await _regenerate_view(self.db_collection, interaction.user, interaction.message, DaySelect)

class OcrPrefillDaySelect(ui.Select):
    """Used only by OcrFallbackView, not the ordinary /addclass flow (that's still plain
    DaySelect, untouched). Picking a day opens the ordinary AddClassModal with its subject
    field pre-filled from OCR, so the user only has to type time/room/professor."""

    def __init__(self, db_collection, prefill_subject: str):
        self.db_collection = db_collection
        self.prefill_subject = prefill_subject
        options = [discord.SelectOption(label=th, value=th, emoji="🗓️") for th, en in DAYS_TH_EN]
        super().__init__(
            placeholder=f"{prefill_subject}: เลือกวันเรียน...",
            min_values=1, max_values=1, options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        modal = AddClassModal(self.db_collection, self.values[0], prefill_subject=self.prefill_subject)
        await interaction.response.send_modal(modal)
        self.placeholder = f"{self.prefill_subject}: {self.values[0]} ✅ (กรอกเวลา/ห้องในฟอร์มที่เปิดขึ้น)"
        self.disabled = True
        try:
            await interaction.message.edit(view=self.view)
        except discord.HTTPException:
            pass


class OcrFallbackView(ui.View):
    """Shown when the KMUTNB API couldn't be reached for one or more OCR-detected course codes
    (network error, the service rejecting server-side requests, etc.). Each one still goes
    through the ordinary manual add-class path -- a day picker, then the usual AddClassModal --
    just with the subject field pre-filled from OCR so there's less to retype by hand."""

    def __init__(self, author: discord.Member, db_collection, candidates: list):
        super().__init__(timeout=300)
        self.author = author
        for cand in candidates[:5]:  # stay within Discord's 5-action-row-per-view limit
            subject = cand.course_code + (f" S.{cand.section}" if cand.section else "")
            self.add_item(OcrPrefillDaySelect(db_collection, subject))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user != self.author:
            await interaction.response.send_message("เมนูนี้ไม่ใช่ของคุณนะ!", ephemeral=True)
            return False
        return True

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True


class delSubjectSelect(BaseSubjectSelect):
    def __init__(self, db, author, options):
        super().__init__(db, author, options, placeholder="เลือกวิชาที่จะลบ...")

    async def callback(self, interaction: discord.Interaction):
        selected_value = self.values[0]
        name, day_key, time, room , prof= await self._find_subject_data(selected_value)

        if name:
            view = ConfirmView(
                db=self.db_collection,
                user_id=self.author.id,
                day_key=day_key,
                subject_name=name,
                subject_room=room,
                subject_professor=prof,
                original_msg=interaction.message
            )
            day_th = DAY_EN_TO_TH.get(day_key, day_key)
            await interaction.response.send_message(
                f"⚠️ **ยืนยันการลบ?**\nคุณต้องการลบวิชา **{name}** (วัน{day_th}) ใช่หรือไม่?", 
                view=view, 
                ephemeral=True
            )
        else:
            await interaction.response.send_message("❌ หาวิชาไม่เจอ (อาจถูกลบไปแล้ว)", ephemeral=True)

class editSubjectSelect(BaseSubjectSelect):
    def __init__(self, db, author : discord.Member, options):
        super().__init__(db, author, options, placeholder="เลือกวิชาที่จะแก้ไข...")
        
    async def callback(self, interaction: discord.Interaction):
        selected_value = self.values[0]
        name, day_key, time, room, prof = await self._find_subject_data(selected_value)

        if not name:
            await interaction.response.send_message("❌ ไม่พบข้อมูล", ephemeral=True)
            return
            
        modal=EditInfoModal(db_collection=self.db_collection,
                            time_=time,
                            subject_=name,
                            room_=room,
                            date_=day_key,
                            prof_ = prof,
                            original_msg=interaction.message
                            ) 
        await interaction.response.send_modal(modal)
        await asyncio.sleep(0.5)
        await _regenerate_view(self.db_collection, interaction.user, interaction.message, editSubjectSelect)


class ConfirmView(ui.View):
    def __init__(self, db, user_id, day_key, subject_name, subject_room,subject_professor,original_msg):
        super().__init__(timeout=60)
        self.db = db
        self.user_id = user_id
        self.day_key = day_key
        self.subject_name = subject_name
        self.subject_room = subject_room
        self.subject_professor = subject_professor
        self.original_message = original_msg

    @ui.button(label="ยืนยันลบ", style=discord.ButtonStyle.danger, emoji="🗑️")
    async def confirm(self, interaction: discord.Interaction, button: ui.Button):
        await self.db.update_one(
            {"user_id": self.user_id},
            {"$pull": {self.day_key: {"name": self.subject_name,"room": self.subject_room,"professor": self.subject_professor}}}
        )
        
        await interaction.response.edit_message(
            content=f"✅ ลบวิชา **{self.subject_name}** (วัน{DAY_EN_TO_TH.get(self.day_key, self.day_key)}) เรียบร้อยแล้ว!",
            view=None
        )
        await _regenerate_view(self.db, interaction.user, self.original_message, delSubjectSelect)
        self.stop()

    @ui.button(label="ยกเลิก", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: ui.Button):
        await interaction.response.edit_message(content="❌ ยกเลิกการลบแล้ว", view=None)
        self.value = False
        self.stop()


class AddClassView(ui.View):
    def __init__(self, author: discord.Member, db_collection, Selector: ui.Select):
        super().__init__(timeout=180)
        self.author = author
        self.db_collection = db_collection
        self.add_item(Selector)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user != self.author:
            await interaction.response.send_message("ปุ่มนี้ไม่ใช่ของคุณนะ!", ephemeral=True)
            return False
        return True


# --- OCR timetable import review ---

OCR_SELECTS_PER_PAGE = 4

class ResolvedCourse:
    """A course+section the bot is confident about (an explicit "S.N" was read and matched
    exactly one section, or the code only has one section offered this term) -- added as-is
    on confirm, no further input needed."""

    def __init__(self, course: CourseClass, source_text: str):
        self.course = course
        self.source_text = source_text


class AmbiguousCourse:
    """A detected course code where the screenshot's section couldn't be pinned down (no "S.N"
    token read, or it didn't match any section the API returned) -- the user picks one of the
    real sections via a Select, or leaves it alone to skip it."""

    def __init__(self, course_code: str, options: list, source_text: str):
        self.course_code = course_code
        self.options = options  # list[CourseClass]
        self.source_text = source_text
        self.chosen = None  # CourseClass | None


async def write_course_to_schedule(db_collection, user_id: int, course: CourseClass):
    """Pushes one meeting entry per day the course meets, in the same shape AddClassModal
    writes. Returns (added, skipped_as_duplicate)."""
    existing = await db_collection.find_one({"user_id": user_id}) or {}
    subject_name = f"{course.coursecode} {course.coursename}".strip()
    professor = format_instructors(course.classinstructorname)

    added, skipped = 0, 0
    for entry in parse_classtime(course.classtime):
        time_str = f"{entry.start_time}-{entry.end_time}"
        already_there = any(
            s.get("name") == subject_name and s.get("time") == time_str
            for s in existing.get(entry.day_en, [])
        )
        if already_there:
            skipped += 1
            continue
        await db_collection.update_one(
            {"user_id": user_id},
            {"$push": {entry.day_en: {
                "name": subject_name, "time": time_str, "room": entry.room, "professor": professor,
            }}},
            upsert=True,
        )
        added += 1
    return added, skipped


def _section_option_label(course: CourseClass) -> str:
    meetings = parse_classtime(course.classtime)
    when = ", ".join(f"{m.day_th} {m.start_time}-{m.end_time}" for m in meetings) or "ไม่พบเวลาเรียน"
    return f"S.{course.sectioncode} • {when}"[:100]


class SectionPickSelect(ui.Select):
    def __init__(self, ambiguous: AmbiguousCourse):
        self.ambiguous = ambiguous
        options = [
            discord.SelectOption(label=_section_option_label(c), value=str(i),
                                  description=c.coursename[:100])
            for i, c in enumerate(ambiguous.options[:25])
        ]
        super().__init__(
            placeholder=f"วิชา {ambiguous.course_code}: เลือกตอนเรียน...",
            min_values=1, max_values=1, options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        self.ambiguous.chosen = self.ambiguous.options[int(self.values[0])]
        self.placeholder = f"วิชา {self.ambiguous.course_code}: เลือก S.{self.ambiguous.chosen.sectioncode} แล้ว ✅"
        for opt in self.options:
            opt.default = (opt.value == self.values[0])
        await interaction.response.edit_message(view=self.view)


class OcrReviewView(ui.View):
    """Shown after /addclassimage OCRs a screenshot and looks each detected course code up
    against the KMUTNB API. `resolved` entries are added as-is on confirm; each `ambiguous`
    entry needs a section picked from its own Select first, or it's skipped."""

    def __init__(self, author: discord.Member, db_collection,
                 resolved: list, ambiguous: list, not_found: list):
        super().__init__(timeout=180)
        self.author = author
        self.db_collection = db_collection
        self.resolved = resolved  # list[ResolvedCourse]
        self.ambiguous = ambiguous  # list[AmbiguousCourse]
        self.not_found = not_found  # list[str] course codes with zero API matches this term
        self.message: discord.Message | None = None

        # Discord allows 5 component rows and the buttons use one, so show 4 Selects at a
        # time; confirm saves this batch and then re-shows the view for the next 4.
        self.shown = ambiguous[:OCR_SELECTS_PER_PAGE]
        self.remaining = ambiguous[OCR_SELECTS_PER_PAGE:]
        for amb in self.shown:
            self.add_item(SectionPickSelect(amb))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user != self.author:
            await interaction.response.send_message("ปุ่มนี้ไม่ใช่ของคุณนะ!", ephemeral=True)
            return False
        return True

    @ui.button(label="ยืนยันเพิ่มลงตาราง", style=discord.ButtonStyle.success, emoji="✅")
    async def confirm(self, interaction: discord.Interaction, button: ui.Button):
        self.stop()
        to_add = [r.course for r in self.resolved] + [a.chosen for a in self.shown if a.chosen]

        # Answer Discord right away (it allows 3s) and lock the buttons so a double click
        # can't save twice; the DB writes below can take longer than that for a full timetable.
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(content="⏳ กำลังบันทึกลงตาราง...", view=self)

        total_added, total_skipped = 0, 0
        for course in to_add:
            added, skipped = await write_course_to_schedule(self.db_collection, interaction.user.id, course)
            total_added += added
            total_skipped += skipped

        unpicked = [a.course_code for a in self.shown if not a.chosen]
        lines = []
        if to_add:
            lines.append(f"✅ เพิ่มแล้ว {len(to_add)} วิชา ({total_added} คาบเรียนต่อสัปดาห์)")
        if total_skipped:
            lines.append(f"⏭️ ข้าม {total_skipped} คาบที่มีอยู่แล้วในตาราง")
        if unpicked:
            lines.append(f"⚠️ ยังไม่ได้เลือกตอนเรียนสำหรับ: {', '.join(unpicked)}")
        if self.not_found:
            lines.append(f"❓ หารหัสวิชานี้ไม่เจอในเทอมที่เลือก: {', '.join(self.not_found)}")

        if self.remaining:
            # Next batch of section picks; what was just saved is reported above it.
            next_view = OcrReviewView(self.author, self.db_collection, [], self.remaining, [])
            next_view.message = self.message
            lines.append(f"🔽 เลือกตอนเรียนต่ออีก {len(self.remaining)} วิชาด้านล่าง แล้วกดยืนยันอีกครั้ง")
            await interaction.edit_original_response(
                content="\n".join(lines),
                embed=build_ocr_review_embed([], self.remaining, [], unmatched_text=False),
                view=next_view,
            )
            return

        if not to_add:
            lines.insert(0, "ไม่มีวิชาที่จะเพิ่ม (ยังไม่ได้เลือกตอนเรียนเลย)")
        lines.append("ตรวจสอบได้ที่ `/myschedule` และแก้ไข/ลบได้ที่ `/editclass`, `/delclass`")
        await interaction.edit_original_response(content="\n".join(lines), embed=None, view=None)

    @ui.button(label="ยกเลิก", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: ui.Button):
        await interaction.response.edit_message(content="❌ ยกเลิกแล้ว ไม่มีอะไรถูกบันทึก", embed=None, view=None)
        self.stop()

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


def build_ocr_review_embed(resolved: list, ambiguous: list, not_found: list,
                            unmatched_text: bool) -> discord.Embed:
    embed = discord.Embed(
        title="📸 ตรวจสอบก่อนเพิ่มเข้าตาราง",
        description="ตรวจความถูกต้องก่อนกดยืนยัน ข้อมูลวิชา/เวลา/ห้องมาจากฐานข้อมูล Reg โดยตรง ไม่ได้อ่านจากภาพ",
        color=discord.Color.blurple(),
    )
    if resolved:
        lines = []
        for r in resolved[:15]:
            meetings = parse_classtime(r.course.classtime)
            when = "; ".join(f"{m.day_th} {m.start_time}-{m.end_time} ห้อง {m.room}" for m in meetings)
            lines.append(f"**{r.course.coursecode} S.{r.course.sectioncode}** {r.course.coursename}\n{when}")
        embed.add_field(name=f"✅ พร้อมเพิ่ม ({len(resolved)})", value="\n\n".join(lines)[:1024], inline=False)
    if ambiguous:
        codes = ", ".join(a.course_code for a in ambiguous)
        if len(ambiguous) > OCR_SELECTS_PER_PAGE:
            codes += f"\n(เลือกได้ทีละ {OCR_SELECTS_PER_PAGE} วิชา กดยืนยันแล้วจะขึ้นชุดถัดไปให้)"
        embed.add_field(name=f"🔽 ต้องเลือกตอนเรียน ({len(ambiguous)})", value=codes[:1024], inline=False)
    if not_found:
        embed.add_field(name=f"❓ หาไม่เจอในเทอมนี้ ({len(not_found)})", value=", ".join(not_found)[:1024], inline=False)
    if unmatched_text:
        embed.set_footer(text="พบข้อความอื่นในภาพที่ไม่ใช่รหัสวิชา 9 หลัก ข้ามไปแล้ว")
    return embed