import discord, re, asyncio
from discord import ui

from components import kit
from kmutnb_api import CourseClass
from ocr.class_schedule_parser import parse_classtime, format_instructors

# --- Configuration ---
DAYS_TH_EN = [
    ("จันทร์", "Mon"),
    ("อังคาร", "Tue"),
    ("พุธ", "Wed"),
    ("พฤหัสบดี", "Thu"),
    ("ศุกร์", "Fri"),
    ("เสาร์", "Sat"),
    ("อาทิตย์", "Sun"),
]
DAY_TH_TO_EN = {th: en for th, en in DAYS_TH_EN}
DAY_EN_TO_TH = {en: th for th, en in DAYS_TH_EN}

async def _validate_time_room(interaction: discord.Interaction, time: str, room: str) -> tuple[str, str] | None:
    time_pattern = r"^([0-1]?\d|2[0-3]):([0-5]\d)\s*-\s*([0-1]?\d|2[0-3]):([0-5]\d)$"
    if not re.match(time_pattern, time):
        await interaction.response.send_message(
            embed=kit.error("รูปแบบเวลาไม่ถูกต้อง", "กรุณาใช้รูปแบบ `HH:MM-HH:MM` (เช่น 09:00-12:00)"),
            ephemeral=True
        )
        return None

    room_final = "ไม่ระบุ"
    if room and room != "ไม่ระบุ":
        room_pattern = r"(^[A-Za-z]?\d{0,3}-[A-Za-z0-9]{2,6}(?:/[A-Za-z0-9]+)?$)|^-$"
        if not re.match(room_pattern, room):
            await interaction.response.send_message(
                embed=kit.error("รหัสห้องไม่ถูกต้อง", "กรุณาใช้รูปแบบเช่น `72-405`, `46-B503` หรือ `-` หากไม่มีห้องเรียน"),
                ephemeral=True
            )
            return None
        room_final = room
        
    return time, room_final


def _clean_section(raw: str) -> str:
    """'1', 's1' and 'S.1' all become 'S.1' (labs 'L.1'); blank or '-' means no section."""
    section = raw.strip().upper()
    match = re.fullmatch(r"([SL]?)\.?\s*(\d+)", section)
    if match:
        return f"{match[1] or 'S'}.{match[2]}"
    return "" if section == "-" else section


async def get_user_schedule(db_collection, guild_id: int, user_id: int):
    # `db_collection` is the ScheduleRepo. Returns {"Mon": [{name,time,room,professor,section}, ...], ...}
    # (only days that have classes) or None when the user has no classes. `guild_id` is kept in
    # the signature for the existing call sites but schedules are not scoped per-guild.
    return await db_collection.get(user_id)

async def generate_options(db, guild_id, user_id):
    doc = await get_user_schedule(db, guild_id, user_id)
    if not doc:
        return []

    options = []
    for _, date_key in DAYS_TH_EN:
        subjects_list = doc.get(date_key)
        if not subjects_list: continue
        
        day_th = DAY_EN_TO_TH.get(date_key, date_key)

        for idx, sub in enumerate(subjects_list):
            name = sub.get("name")
            room = sub.get("room", "ไม่ระบุ")
            # A lecture and its lab share name, day and room; section and time tell them apart.
            when = " ".join(p for p in (day_th, sub.get("section"), sub.get("time")) if p)
            # Index into the day's list, not the name: two classes with the same name on
            # the same day (e.g. lecture + lab) would otherwise produce the same option
            # value, which Discord rejects as a duplicate.
            value_id = f"{date_key}-{idx}"

            options.append(discord.SelectOption(
                label=name[:100],
                description=f"{when} - ห้อง {room}"[:100],
                value=value_id,
                emoji="📚"
            ))
    return options

async def _regenerate_view(db_collection, user, original_msg, SelectorClass):
    if original_msg is None:
        return
    try:
        guild_id = user.guild.id if getattr(user, "guild", None) else 0
        new_options = await generate_options(db_collection, guild_id, user.id)
    except Exception as exc:
        print(f"[SCHEDULE] Failed to refresh view options: {type(exc).__name__}: {exc}", flush=True)
        return

    try:
        if new_options:
            new_selector = SelectorClass(db_collection, user, options=new_options[:25])
            if SelectorClass is delSubjectSelect:
                new_view = DelClassView(user, db_collection, new_selector)
            else:
                new_view = AddClassView(user, db_collection, new_selector)
            new_view.message = original_msg
            await original_msg.edit(view=new_view)
        else:
            await original_msg.edit(content=None, embed=kit.success(description="คุณจัดการวิชาเรียนหมดแล้ว!"), view=None)
    except discord.HTTPException:
        pass

def class_card(title: str, subject: str, day_th: str, time: str, room: str, prof: str,
               section: str) -> discord.Embed:
    embed = kit.success(title, f"**{subject}** {section}".strip())
    embed.add_field(name="🗓️ วัน", value=day_th, inline=True)
    embed.add_field(name="⏰ เวลา", value=f"`{time}`", inline=True)
    embed.add_field(name="📍 ห้อง", value=f"`{room}`", inline=True)
    embed.add_field(name="👨‍🏫 อาจารย์", value=prof or "-", inline=False)
    return embed


def _section_input(default: str) -> ui.TextInput:
    return ui.TextInput(
        label="ตอนเรียน (หากไม่มีให้เว้นว่าง)",
        placeholder="S.1",
        required=False,
        max_length=10,
        default=default[:10] or None,
    )


class EditInfoModal(ui.Modal,title="แก้ไขข้อมูลรายวิชา"):
    
    def __init__(self,db_collection,time_,subject_,room_,date_,prof_,section_,original_msg):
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
            # Imported classes can list several instructors, well past 50 characters
            max_length=max(50, len(self.prof)),
            default=self.prof
        )
        self.section_input = _section_input(section_)
        
        self.time_input = time_input
        self.subject_input = subject_input
        self.room_input = room_input
        self.prof_input = prof_input

        self.add_item(self.time_input)
        self.add_item(self.subject_input)
        self.add_item(self.room_input)
        self.add_item(self.prof_input)
        self.add_item(self.section_input)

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
        section = _clean_section(self.section_input.value)

        try:
            await self.db_collection.update(
                interaction.user.id, self.date, self.subject, self.time,
                subject, time, room_final, prof, section
            )
        except Exception as exc:
            print(f"[SCHEDULE] Failed to update class: {type(exc).__name__}: {exc}", flush=True)
            await interaction.response.send_message(
                embed=kit.error("บันทึกการแก้ไขไม่สำเร็จ", "ไม่สามารถเชื่อมต่อฐานข้อมูลได้ กรุณาลองใหม่อีกครั้ง"),
                ephemeral=True,
            )
            return

        await interaction.response.send_message(
            embed=class_card("แก้ไขวิชาแล้ว", subject, DAY_EN_TO_TH.get(self.date), time, room_final, prof, section),
            ephemeral=True
        )
        await _regenerate_view(self.db_collection, interaction.user, self.original_msg, editSubjectSelect)
    


class AddClassModal(ui.Modal, title="เพิ่มวิชาในตารางเรียน"):
    def __init__(
        self,
        db_collection,
        selected_day_th: str,
        prefill_subject: str = "",
        prefill_room: str = "",
        prefill_prof: str = "",
        prefill_section: str = "",
    ):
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
            default=prefill_subject[:100] if prefill_subject else None,
        )
        self.room_input = ui.TextInput(
            label="ห้องเรียน (หากไม่มีให้ใส่ -)",
            placeholder="72-405",
            required=True,
            max_length=50,
            default=prefill_room[:50] if prefill_room else None,
        )
        self.prof_input = ui.TextInput(
            label="อาจารย์ (หากไม่มีให้ใส่ -)",
            placeholder="Prof. John Doe",
            required=True,
            max_length=50,
            default=prefill_prof[:50] if prefill_prof else None,
        )
        self.section_input = _section_input(prefill_section)
        for item in (self.time_input, self.subject_input, self.room_input, self.prof_input, self.section_input):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction):
        day_en = DAY_TH_TO_EN.get(self.selected_day_th)
        if not day_en:
            await interaction.response.send_message(embed=kit.error(description="เกิดข้อผิดพลาดเกี่ยวกับวัน"), ephemeral=True)
            return

        time = self.time_input.value.strip()
        subject_raw = self.subject_input.value
        subject = re.sub(r"\s+", " ", subject_raw.strip())
        room = self.room_input.value.strip()
        prof = self.prof_input.value.strip()
        section = _clean_section(self.section_input.value)

        validation_result = await _validate_time_room(interaction, time, room)
        if validation_result is None:
            return
        time, room_final = validation_result
        
        try:
            await self.db_collection.add(
                interaction.user.id, day_en, subject, time, room_final, prof, section
            )
        except Exception as exc:
            print(f"[SCHEDULE] Failed to add class: {type(exc).__name__}: {exc}", flush=True)
            await interaction.response.send_message(
                embed=kit.error("บันทึกวิชาไม่สำเร็จ", "ไม่สามารถเชื่อมต่อฐานข้อมูลได้ กรุณาลองใหม่อีกครั้ง"),
                ephemeral=True,
            )
            return

        await interaction.response.send_message(
            embed=class_card("บันทึกวิชาแล้ว", subject, self.selected_day_th, time, room_final, prof, section),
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
            return (None,) * 6
        try:
            day_key, idx_str = selected_value.split('-', 1)
            idx = int(idx_str)
        except ValueError:
            return (None,) * 6

        subjects = doc.get(day_key, [])
        if 0 <= idx < len(subjects):
            sub = subjects[idx]
            return (
                sub.get("name"),
                day_key,
                sub.get("time", "00:00"),
                sub.get("room", "ไม่ระบุ"),
                sub.get("professor", "ไม่ระบุ"),
                sub.get("section", "")
            )

        return (None,) * 6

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
        # Reset the picker so it can be used again. (DaySelect takes only `db`, so it can't go
        # through _regenerate_view, which is for the subject pickers.)
        fresh = AddClassView(interaction.user, self.db_collection, DaySelect(self.db_collection))
        fresh.message = interaction.message
        try:
            await interaction.message.edit(view=fresh)
        except discord.HTTPException:
            pass

class OcrPrefillDaySelect(ui.Select):
    """Used only by OcrFallbackView, not the ordinary /addclass flow (that's still plain
    DaySelect, untouched). Picking a day opens the ordinary AddClassModal with fields
    pre-filled from OCR, so the user only has to fill in missing details."""

    def __init__(
        self,
        db_collection,
        prefill_subject: str,
        prefill_room: str = "",
        prefill_prof: str = "",
        prefill_section: str = "",
    ):
        self.db_collection = db_collection
        self.prefill_subject = prefill_subject
        self.prefill_room = prefill_room
        self.prefill_prof = prefill_prof
        self.prefill_section = prefill_section
        options = [discord.SelectOption(label=th, value=th, emoji="🗓️") for th, en in DAYS_TH_EN]
        super().__init__(
            placeholder=f"{prefill_subject[:70]}: เลือกวันเรียน..."[:150],
            min_values=1, max_values=1, options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        modal = AddClassModal(
            self.db_collection,
            self.values[0],
            prefill_subject=self.prefill_subject,
            prefill_room=self.prefill_room,
            prefill_prof=self.prefill_prof,
            prefill_section=self.prefill_section,
        )
        await interaction.response.send_modal(modal)
        self.placeholder = f"{self.prefill_subject[:60]}: {self.values[0]} ✅ (กรอกเวลา/ห้องในฟอร์มที่เปิดขึ้น)"[:150]
        self.disabled = True
        try:
            await interaction.message.edit(view=self.view)
        except discord.HTTPException:
            pass


class OcrFallbackView(kit.OwnerView):
    """Shown when the KMUTNB API couldn't be reached and OCR could not extract the meeting
    day/time for one or more detected course codes. Each one goes through the ordinary manual
    add-class path with whatever OCR read (subject/room/professor) pre-filled."""

    def __init__(self, author: discord.Member, db_collection, candidates: list):
        super().__init__(author, timeout=300)
        self.author = author
        for cand in candidates[:4]:  # leave row 4 for CloseButton (Discord 5-row limit)
            subject = f"{cand.course_code} {getattr(cand, 'display_name', '')}".strip()[:100]
            prof = getattr(cand, "professor", "") or ""
            self.add_item(OcrPrefillDaySelect(
                db_collection, subject, prefill_prof=prof, prefill_section=cand.section_label
            ))
        self.add_item(kit.CloseButton(label="ปิดเมนู", text="ปิดเมนูแล้ว", row=min(len(self.children), 4)))


class delSubjectSelect(BaseSubjectSelect):
    def __init__(self, db, author, options):
        super().__init__(db, author, options, placeholder="เลือกวิชาที่จะลบ...")

    async def callback(self, interaction: discord.Interaction):
        selected_value = self.values[0]
        name, day_key, time, room, prof, _ = await self._find_subject_data(selected_value)

        if name:
            view = ConfirmView(
                db=self.db_collection,
                user_id=self.author.id,
                day_key=day_key,
                subject_name=name,
                subject_time=time,
                subject_room=room,
                subject_professor=prof,
                original_msg=interaction.message
            )
            day_th = DAY_EN_TO_TH.get(day_key, day_key)
            await interaction.response.send_message(
                embed=kit.warn("ยืนยันการลบ?", f"คุณต้องการลบวิชา **{name}** (วัน{day_th}) ใช่หรือไม่?"),
                view=view,
                ephemeral=True
            )
        else:
            await interaction.response.send_message(embed=kit.error(description="หาวิชาไม่เจอ (อาจถูกลบไปแล้ว)"), ephemeral=True)

class editSubjectSelect(BaseSubjectSelect):
    def __init__(self, db, author : discord.Member, options):
        super().__init__(db, author, options, placeholder="เลือกวิชาที่จะแก้ไข...")
        
    async def callback(self, interaction: discord.Interaction):
        selected_value = self.values[0]
        name, day_key, time, room, prof, section = await self._find_subject_data(selected_value)

        if not name:
            await interaction.response.send_message(embed=kit.error(description="ไม่พบข้อมูล"), ephemeral=True)
            return
            
        modal=EditInfoModal(db_collection=self.db_collection,
                            time_=time,
                            subject_=name,
                            room_=room,
                            date_=day_key,
                            prof_ = prof,
                            section_=section,
                            original_msg=interaction.message
                            ) 
        await interaction.response.send_modal(modal)
        await asyncio.sleep(0.5)
        await _regenerate_view(self.db_collection, interaction.user, interaction.message, editSubjectSelect)


class _IdOnly:
    """Minimal stand-in so OwnerView can compare ids when only a user id is known."""
    def __init__(self, id): self.id = id


class ConfirmView(kit.OwnerView):
    """Delete confirmation. Only the person who opened the menu can confirm or cancel it."""
    not_owner_text = "ปุ่มนี้ไม่ใช่ของคุณนะ!"

    def __init__(self, db, user_id, day_key, subject_name, subject_time, subject_room, subject_professor, original_msg):
        super().__init__(_IdOnly(user_id), timeout=60)
        self.db = db
        self.user_id = user_id
        self.day_key = day_key
        self.subject_name = subject_name
        self.subject_time = subject_time
        self.subject_room = subject_room
        self.subject_professor = subject_professor
        self.original_message = original_msg

    @ui.button(label="ยืนยันลบ", style=discord.ButtonStyle.danger, emoji="🗑️")
    async def confirm(self, interaction: discord.Interaction, button: ui.Button):
        try:
            await self.db.delete(
                self.user_id, self.day_key, self.subject_name, self.subject_time,
                self.subject_room, self.subject_professor
            )
        except Exception as exc:
            print(f"[SCHEDULE] Failed to delete class: {type(exc).__name__}: {exc}", flush=True)
            await interaction.response.edit_message(
                content=None,
                embed=kit.error("ลบวิชาไม่สำเร็จ", "ไม่สามารถเชื่อมต่อฐานข้อมูลได้ กรุณาลองใหม่อีกครั้ง"),
                view=None,
            )
            self.stop()
            return

        await interaction.response.edit_message(
            content=None,
            embed=kit.success(description=f"ลบวิชา **{self.subject_name}** (วัน{DAY_EN_TO_TH.get(self.day_key, self.day_key)}) เรียบร้อยแล้ว!"),
            view=None
        )
        await _regenerate_view(self.db, interaction.user, self.original_message, delSubjectSelect)
        self.stop()

    @ui.button(label="ยกเลิก", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: ui.Button):
        await interaction.response.edit_message(content=None, embed=kit.info(description="ยกเลิกการลบแล้ว"), view=None)
        self.stop()


class ConfirmDeleteAllView(kit.OwnerView):
    """Confirmation prompt before wiping every class in a user's schedule."""
    not_owner_text = "ปุ่มนี้ไม่ใช่ของคุณนะ!"

    def __init__(self, db, user_id: int, total_count: int, original_msg: discord.Message | None):
        super().__init__(_IdOnly(user_id), timeout=60)
        self.db = db
        self.user_id = user_id
        self.total_count = total_count
        self.original_message = original_msg

    @ui.button(label="ยืนยันลบทั้งหมด", style=discord.ButtonStyle.danger, emoji="🗑️")
    async def confirm(self, interaction: discord.Interaction, button: ui.Button):
        self.stop()
        try:
            deleted = await self.db.delete_all(self.user_id)
        except Exception as exc:
            print(f"[SCHEDULE] Failed to delete all classes: {type(exc).__name__}: {exc}", flush=True)
            await interaction.response.edit_message(
                content=None,
                embed=kit.error("ลบวิชาทั้งหมดไม่สำเร็จ", "ไม่สามารถเชื่อมต่อฐานข้อมูลได้ กรุณาลองใหม่อีกครั้ง"),
                view=None,
            )
            return

        await interaction.response.edit_message(
            content=None,
            embed=kit.success(description=f"ลบตารางเรียนทั้งหมดเรียบร้อยแล้ว ({deleted} คาบ)!"),
            view=None,
        )
        if self.original_message is not None:
            try:
                await self.original_message.edit(
                    content=None,
                    embed=kit.success(description=f"ลบตารางเรียนทั้งหมดเรียบร้อยแล้ว ({deleted} คาบ)!"),
                    view=None,
                )
            except discord.HTTPException:
                pass

    @ui.button(label="ยกเลิก", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: ui.Button):
        await interaction.response.edit_message(content=None, embed=kit.info(description="ยกเลิกการลบทั้งหมดแล้ว"), view=None)
        self.stop()


class AddClassView(kit.OwnerView):
    """Container for one select menu, with a Close button so the user can back out any time."""
    not_owner_text = "ปุ่มนี้ไม่ใช่ของคุณนะ!"

    def __init__(self, author: discord.Member, db_collection, Selector: ui.Select):
        super().__init__(author, timeout=180)
        self.author = author
        self.db_collection = db_collection
        self.add_item(Selector)
        self.add_item(kit.CloseButton(label="ปิดเมนู", text="ปิดเมนูแล้ว", row=1))


class DelClassView(kit.OwnerView):
    """Delete-class menu: pick one subject from the dropdown, or wipe the whole schedule."""
    not_owner_text = "ปุ่มนี้ไม่ใช่ของคุณนะ!"

    def __init__(self, author: discord.Member, db_collection, selector: ui.Select):
        super().__init__(author, timeout=180)
        self.author = author
        self.db_collection = db_collection
        self.add_item(selector)

        delete_all_btn = ui.Button(
            label="ลบวิชาทั้งหมด",
            style=discord.ButtonStyle.danger,
            emoji="🗑️",
            row=1,
        )
        delete_all_btn.callback = self._on_delete_all
        self.add_item(delete_all_btn)
        self.add_item(kit.CloseButton(label="ปิดเมนู", text="ปิดเมนูแล้ว", row=1))

    async def _on_delete_all(self, interaction: discord.Interaction):
        try:
            doc = await self.db_collection.get(self.author.id)
        except Exception as exc:
            print(f"[SCHEDULE] Failed to fetch schedule for delete_all: {type(exc).__name__}: {exc}", flush=True)
            await interaction.response.send_message(
                embed=kit.error("ดึงข้อมูลไม่สำเร็จ", "ไม่สามารถเชื่อมต่อฐานข้อมูลได้ กรุณาลองใหม่อีกครั้ง"),
                ephemeral=True,
            )
            return

        total = sum(len(items) for items in (doc or {}).values())
        if total == 0:
            await interaction.response.send_message(
                embed=kit.info(description="ตารางเรียนว่างอยู่แล้ว ไม่มีวิชาให้ลบ"),
                ephemeral=True,
            )
            return

        confirm_view = ConfirmDeleteAllView(
            db=self.db_collection,
            user_id=self.author.id,
            total_count=total,
            original_msg=interaction.message or self.message,
        )
        await interaction.response.send_message(
            embed=kit.warn(
                "ยืนยันลบวิชาทั้งหมด?",
                f"คุณต้องการลบตารางเรียนทั้งหมด (**{total} คาบ**) ใช่หรือไม่?\nการกระทำนี้ไม่สามารถย้อนกลับได้",
            ),
            view=confirm_view,
            ephemeral=True,
        )


# --- OCR timetable import review ---

OCR_SELECTS_PER_PAGE = 4

class ResolvedCourse:
    """A course+section ready to add on confirm — either matched via the KMUTNB API
    or parsed directly from the timetable screenshot by OCR when the API is unavailable."""

    def __init__(self, course: CourseClass, source_text: str, *, from_ocr: bool = False):
        self.course = course
        self.source_text = source_text
        self.from_ocr = from_ocr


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
    writes. A meeting that is already saved only gets its section filled in if it has none.
    Returns (added, skipped_as_duplicate, sections_filled)."""
    existing = await db_collection.get(user_id) or {}
    subject_name = f"{course.coursecode} {course.coursename}".strip()[:100]
    professor = format_instructors(course.classinstructorname)

    added, skipped, filled = 0, 0, 0
    for entry in parse_classtime(course.classtime):
        time_str = f"{entry.start_time}-{entry.end_time}"
        # When OCR read no section, to_course_class() still puts a stand-in "S.1" in classtime.
        section = entry.section if course.sectioncode else ""
        # Match on course code: the same class is saved under its Thai name when it came from
        # the screenshot and its English name when it came from the Reg API.
        saved = next((
            s for s in existing.get(entry.day_en, [])
            if s["name"].split(" ")[0] == course.coursecode and s["time"] == time_str
        ), None)
        if saved is None:
            await db_collection.add(user_id, entry.day_en, subject_name, time_str, entry.room, professor, section)
            added += 1
        elif section and not saved["section"]:
            await db_collection.update(
                user_id, entry.day_en, saved["name"], time_str,
                saved["name"], time_str, saved["room"], saved["professor"], section,
            )
            filled += 1
        else:
            skipped += 1
    return added, skipped, filled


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


class OcrReviewView(kit.OwnerView):
    """Shown after /addclassimage OCRs a screenshot and looks each detected course code up
    against the KMUTNB API. `resolved` entries are added as-is on confirm; each `ambiguous`
    entry needs a section picked from its own Select first, or it's skipped."""

    def __init__(self, author: discord.Member, db_collection,
                 resolved: list, ambiguous: list, not_found: list):
        super().__init__(author, timeout=180)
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

    @ui.button(label="ยืนยันเพิ่มลงตาราง", style=discord.ButtonStyle.success, emoji="✅")
    async def confirm(self, interaction: discord.Interaction, button: ui.Button):
        self.stop()
        to_add = [r.course for r in self.resolved] + [a.chosen for a in self.shown if a.chosen]

        # Answer Discord right away (it allows 3s) and lock the buttons so a double click
        # can't save twice; the DB writes below can take longer than that for a full timetable.
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(content="⏳ กำลังบันทึกลงตาราง...", view=self)

        total_added, total_skipped, total_filled = 0, 0, 0
        failed_courses: list[str] = []
        for course in to_add:
            try:
                added, skipped, filled = await write_course_to_schedule(
                    self.db_collection, interaction.user.id, course
                )
                total_added += added
                total_skipped += skipped
                total_filled += filled
            except Exception as exc:
                print(
                    f"[OCR] Failed writing course {course.coursecode}: {type(exc).__name__}: {exc}",
                    flush=True,
                )
                failed_courses.append(course.coursecode)

        unpicked = [a.course_code for a in self.shown if not a.chosen]
        lines = []
        succeeded_count = len(to_add) - len(failed_courses)
        if succeeded_count > 0:
            lines.append(f"✅ เพิ่มแล้ว {succeeded_count} วิชา ({total_added} คาบเรียนต่อสัปดาห์)")
        if total_filled:
            lines.append(f"🔖 เติมตอนเรียนให้ {total_filled} คาบที่มีอยู่แล้วในตาราง")
        if total_skipped:
            lines.append(f"⏭️ ข้าม {total_skipped} คาบที่มีอยู่แล้วในตาราง")
        if failed_courses:
            lines.append(f"❌ บันทึกไม่สำเร็จ ({len(failed_courses)} วิชา): {', '.join(failed_courses)}")
        if unpicked:
            lines.append(f"⚠️ ยังไม่ได้เลือกตอนเรียนสำหรับ: {', '.join(unpicked)}")
        if self.not_found:
            lines.append(f"❓ หารหัสวิชานี้ไม่เจอในเทอมที่เลือก: {', '.join(self.not_found)}")

        try:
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
        except discord.HTTPException:
            pass

    @ui.button(label="ยกเลิก", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: ui.Button):
        await interaction.response.edit_message(content=None, embed=kit.info(description="ยกเลิกแล้ว ไม่มีอะไรถูกบันทึก"), view=None)
        self.stop()


def build_ocr_review_embed(resolved: list, ambiguous: list, not_found: list,
                            unmatched_text: bool) -> discord.Embed:
    any_ocr = any(getattr(r, "from_ocr", False) for r in resolved)
    all_ocr = bool(resolved) and all(getattr(r, "from_ocr", False) for r in resolved) and not ambiguous
    if all_ocr:
        description = (
            "ตรวจความถูกต้องก่อนกดยืนยัน ข้อมูลนี้อ่านจากภาพตารางโดยตรง (เชื่อมต่อ Reg API ไม่ได้)\n"
            "หากมีตัวสะกดหรือห้องเรียนคลาดเคลื่อน สามารถแก้ทีหลังได้ที่ `/editclass`"
        )
    elif any_ocr:
        description = (
            "ตรวจความถูกต้องก่อนกดยืนยัน บางวิชาอ่านข้อมูลจากภาพตารางโดยตรง "
            "หากมีจุดคลาดเคลื่อนสามารถแก้ทีหลังได้ที่ `/editclass`"
        )
    else:
        description = "ตรวจความถูกต้องก่อนกดยืนยัน ข้อมูลวิชา/เวลา/ห้องมาจากฐานข้อมูล Reg โดยตรง ไม่ได้อ่านจากภาพ"

    embed = discord.Embed(
        title="📸 ตรวจสอบก่อนเพิ่มเข้าตาราง",
        description=description,
        color=kit.SAKURA,
    )
    if resolved:
        lines = []
        for r in resolved[:15]:
            meetings = parse_classtime(r.course.classtime)
            when = "; ".join(f"{m.day_th} {m.start_time}-{m.end_time} ห้อง {m.room}" for m in meetings)
            sec_str = f" S.{r.course.sectioncode}" if r.course.sectioncode else ""
            prof = format_instructors(r.course.classinstructorname)
            prof_line = f"\n👨‍🏫 {prof}" if prof and prof != "-" else ""
            lines.append(f"**{r.course.coursecode}{sec_str}** {r.course.coursename}\n🗓️ {when}{prof_line}")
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