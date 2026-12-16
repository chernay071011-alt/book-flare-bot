import asyncio
import json
import os
from pathlib import Path
from typing import Any

from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

DATA_FILE = Path("bot_data.json")


class ComplaintForm(StatesGroup):
  waiting_target = State()
  waiting_details = State()
  waiting_reject_reason = State()


def load_data() -> dict[str, Any]:
  if not DATA_FILE.exists():
    return {
        "users": {},  # str(user_id): {"username": str|None, "full_name": str, "role": str|None, "left": bool}
        "complaints": {},  # complaint_id: dict
        "next_complaint_id": 1,
        "pinned_message_id": None,
        "pending_rejects": {},  # str(admin_id): complaint_id
    }
  with DATA_FILE.open("r", encoding="utf-8") as f:
    return json.load(f)


def save_data(data: dict[str, Any]) -> None:
  with DATA_FILE.open("w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=2)


def get_env_config() -> tuple[str, int, int | None]:
  token = os.getenv("BOT_TOKEN", "").strip()
  admin_chat_raw = os.getenv("ADMIN_CHAT_ID", "").strip()
  flood_chat_raw = os.getenv("FLOOD_CHAT_ID", "").strip()

  if not token:
    raise RuntimeError("Не задана переменная окружения BOT_TOKEN")
  if not admin_chat_raw:
    raise RuntimeError("Не задана переменная окружения ADMIN_CHAT_ID")

  admin_chat_id = int(admin_chat_raw)
  flood_chat_id = int(flood_chat_raw) if flood_chat_raw else None
  return token, admin_chat_id, flood_chat_id


def main_menu_kb() -> ReplyKeyboardMarkup:
  return ReplyKeyboardMarkup(
      keyboard=[
          [KeyboardButton(text="🚨 Подать жалобу")],
          [KeyboardButton(text="🚪 Вход во флуд (скоро)")],
          [KeyboardButton(text="🌙 Рест (скоро)")],
          [
              KeyboardButton(text="❓ Вопрос / помощь (скоро)"),
              KeyboardButton(text="💡 Идея / мнение (скоро)"),
          ],
          [KeyboardButton(text="📊 Оценка чата (скоро)")],
      ],
      resize_keyboard=True,
  )


def cancel_kb() -> InlineKeyboardMarkup:
  return InlineKeyboardMarkup(
      inline_keyboard=[
          [InlineKeyboardButton(text="❌ Отменить", callback_data="cancel_flow")]
      ]
  )


def admin_decision_kb(complaint_id: int) -> InlineKeyboardMarkup:
  return InlineKeyboardMarkup(
      inline_keyboard=[[
          InlineKeyboardButton(
              text="✅ Принять", callback_data=f"cmp_approve:{complaint_id}"
          ),
          InlineKeyboardButton(
              text="❌ Отклонить", callback_data=f"cmp_reject:{complaint_id}"
          ),
      ]]
  )


def admin_approved_kb(complaint_id: int) -> InlineKeyboardMarkup:
  return InlineKeyboardMarkup(
      inline_keyboard=[[
          InlineKeyboardButton(
              text="↩️ Отозвать одобрение",
              callback_data=f"cmp_revoke:{complaint_id}",
          )
      ]]
  )


def skip_reason_kb(complaint_id: int) -> InlineKeyboardMarkup:
  return InlineKeyboardMarkup(
      inline_keyboard=[[
          InlineKeyboardButton(
              text="⏭ Пропустить причину",
              callback_data=f"cmp_skip_reason:{complaint_id}",
          )
      ]]
  )


def remove_user_kb(target_key: str) -> InlineKeyboardMarkup:
  return InlineKeyboardMarkup(
      inline_keyboard=[[
          InlineKeyboardButton(
              text="🗑 Убрать из списка жалоб",
              callback_data=f"cmp_purge:{target_key}",
          )
      ]]
  )


def welcome_text() -> str:
  return (
      "Добро пожаловать в <b>Book Flare</b> 📖✨\n\n"
      "Что здесь можно сделать:\n"
      "🔹 Подать заявку на вступление во флуд\n"
      "🔹 Отправить анонимную жалобу на участника\n"
      "🔹 Оформить заявку на рест\n"
      "🔹 Задать вопрос или получить помощь\n"
      "🔹 Предложить идею по улучшению или высказать мнение о флуде\n"
      "🔹 Пройти еженедельную оценку нашего чата\n\n"
      "В случае чего ты всегда можешь связаться с администрацией прямо через"
      " бота. Функционал будет со временем расширяться — если появятся"
      " предложения, обязательно пиши нам.\n\n"
      "Ниже доступны кнопки — нажимай на ту, которая нужна сейчас 👇"
  )


def upsert_user_from_message(data: dict[str, Any], msg: Message) -> None:
  if not msg.from_user or msg.from_user.is_bot:
    return
  uid = str(msg.from_user.id)
  users = data["users"]
  existing = users.get(
      uid, {"username": None, "full_name": "", "role": None, "left": False}
  )
  new_username = (
      f"@{msg.from_user.username}" if msg.from_user.username else None
  )
  existing["username"] = new_username
  existing["full_name"] = msg.from_user.full_name or existing.get(
      "full_name", ""
  )
  existing["left"] = False
  users[uid] = existing


def find_user_id_by_username(
    data: dict[str, Any], raw_username: str
) -> str | None:
  clean = raw_username.strip().lstrip("@").lower()
  if not clean:
    return None
  for uid, udata in data["users"].items():
    uname = (udata.get("username") or "").lstrip("@").lower()
    if uname and uname == clean:
      return uid
  return None


def parse_target_and_role(text: str) -> tuple[str, str]:
  parts = text.strip().split(maxsplit=1)
  if len(parts) == 2:
    return parts[0].strip(), parts[1].strip()
  return text.strip(), "Роль не указана"


def parse_plus_role_command(text: str) -> tuple[str, str] | None:
  stripped = text.strip()
  if not stripped.startswith("+"):
    return None
  body = stripped[1:].strip()
  if not body:
    return None
  parts = body.split(maxsplit=1)
  if len(parts) < 2:
    return None
  nick = parts[0].strip()
  role = parts[1].strip()
  if not nick or not role:
    return None
  return nick, role


def get_approved_counts_by_target(data: dict[str, Any]) -> dict[str, int]:
  counts: dict[str, int] = {}
  for c in data["complaints"].values():
    if c.get("status") == "approved":
      key = c["target_key"]
      counts[key] = counts.get(key, 0) + 1
  return counts


def get_active_targets(data: dict[str, Any]) -> list[tuple[str, int]]:
  counts = get_approved_counts_by_target(data)
  return [(key, cnt) for key, cnt in counts.items() if cnt > 0]


def purge_target_from_list(data: dict[str, Any], target_key: str) -> int:
  removed = 0
  for c in data["complaints"].values():
    if c.get("target_key") == target_key and c.get("status") == "approved":
      c["status"] = "removed"
      removed += 1
  return removed


def format_pinned_list(data: dict[str, Any]) -> str:
  active_targets = get_active_targets(data)

  if not active_targets:
    return (
        "📌 <b>Актуальный список жалоб (Book Flare)</b>\n\n"
        "Одобренных жалоб пока нет."
    )

  lines = ["📌 <b>Актуальный список жалоб (Book Flare)</b>\n"]
  idx = 1
  for key, cnt in active_targets:
    sample_complaint = next(
        (
            c
            for c in reversed(list(data["complaints"].values()))
            if c.get("target_key") == key
        ),
        None,
    )
    uid = sample_complaint.get("target_user_id") if sample_complaint else None
    udata = data["users"].get(str(uid), {}) if uid else {}

    role = (
        udata.get("role")
        or (sample_complaint.get("target_role") if sample_complaint else None)
        or "Роль не указана"
    )
    username = udata.get("username") or (
        sample_complaint.get("target_username") if sample_complaint else None
    )
    display_user = username or key
    left_mark = " <i>(вышел из чата)</i>" if udata.get("left") else ""

    lines.append(
        f"{idx}. <b>Роль:</b> {role} | <b>Юз:</b> {display_user}{left_mark} |"
        f" <b>Жалоб:</b> {cnt}"
    )
    idx += 1

  return "\n".join(lines)


async def sync_pinned_message(
    bot: Bot, data: dict[str, Any], admin_chat_id: int
) -> None:
  text = format_pinned_list(data)
  pinned_id = data.get("pinned_message_id")

  if pinned_id:
    try:
      await bot.edit_message_text(
          chat_id=admin_chat_id,
          message_id=int(pinned_id),
          text=text,
          parse_mode="HTML",
      )
      return
    except Exception:
      pass

  sent = await bot.send_message(
      chat_id=admin_chat_id, text=text, parse_mode="HTML"
  )
  data["pinned_message_id"] = sent.message_id
  save_data(data)
  try:
    await bot.pin_chat_message(
        chat_id=admin_chat_id,
        message_id=sent.message_id,
        disable_notification=True,
    )
  except Exception:
    pass


async def run_bot() -> None:
  token, admin_chat_id, flood_chat_id = get_env_config()
  bot = Bot(token=token)
  dp = Dispatcher()

  @dp.message(CommandStart())
  async def cmd_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    data = load_data()
    upsert_user_from_message(data, message)

    uid = str(message.from_user.id) if message.from_user else None
    changed = False
    if uid and data["users"].get(uid, {}).get("username"):
      uname = data["users"][uid]["username"]
      for c in data["complaints"].values():
        if c.get("target_user_id") == uid and c.get("target_username") != uname:
          c["target_username"] = uname
          changed = True
    save_data(data)
    if changed:
      await sync_pinned_message(bot, data, admin_chat_id)

    await message.answer(
        welcome_text(), reply_markup=main_menu_kb(), parse_mode="HTML"
    )

  @dp.message(Command("del"))
  async def cmd_delete_from_list(message: Message) -> None:
    if message.chat.id != admin_chat_id or not message.text:
      return
    parts = message.text.strip().split(maxsplit=1)
    if len(parts) < 2:
      await message.reply(
          "Укажи номер строки из списка или юзернейм. Например:\n"
          "<code>/del 1</code> или <code>/del @username</code>",
          parse_mode="HTML",
      )
      return

    arg = parts[1].strip()
    data = load_data()
    active_targets = get_active_targets(data)
    target_key_to_remove: str | None = None

    if arg.isdigit():
      idx = int(arg) - 1
      if 0 <= idx < len(active_targets):
        target_key_to_remove = active_targets[idx][0]
    else:
      clean_arg = arg.lstrip("@").lower()
      for key, _ in active_targets:
        sample = next(
            (
                c
                for c in reversed(list(data["complaints"].values()))
                if c.get("target_key") == key
            ),
            None,
        )
        uid = sample.get("target_user_id") if sample else None
        uname = (
            (data["users"].get(str(uid), {}).get("username") if uid else None)
            or (sample.get("target_username") if sample else "")
            or ""
        ).lstrip("@").lower()
        if uname == clean_arg or key.lower() == f"nick:{clean_arg}":
          target_key_to_remove = key
          break

    if not target_key_to_remove:
      await message.reply("Не нашла такого участника в актуальном списке жалоб.")
      return

    purge_target_from_list(data, target_key_to_remove)
    save_data(data)
    await sync_pinned_message(bot, data, admin_chat_id)
    await message.reply("🗑 Участник и все его жалобы удалены из списка.")

  @dp.callback_query(F.data == "cancel_flow")
  async def cb_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    data = load_data()
    if callback.from_user:
      data["pending_rejects"].pop(str(callback.from_user.id), None)
      save_data(data)
    if callback.message:
      await callback.message.edit_text("Действие отменено.")
    await callback.answer()

  @dp.message(F.text == "🚨 Подать жалобу")
  async def start_complaint(message: Message, state: FSMContext) -> None:
    data = load_data()
    upsert_user_from_message(data, message)
    save_data(data)
    await state.set_state(ComplaintForm.waiting_target)
    await message.answer(
        "✍️ Напиши <b>юзернейм</b> (например, @username) и <b>роль</b>"
        " участника, на которого хочешь подать жалобу.",
        reply_markup=cancel_kb(),
        parse_mode="HTML",
    )

  @dp.message(ComplaintForm.waiting_target)
  async def process_target(message: Message, state: FSMContext) -> None:
    if not message.text:
      await message.answer(
          "Напиши юзернейм и роль текстом.", reply_markup=cancel_kb()
      )
      return

    target_raw, target_role = parse_target_and_role(message.text)
    await state.update_data(target_raw=target_raw, target_role=target_role)
    await state.set_state(ComplaintForm.waiting_details)

    await message.answer(
        "⚠️ Пожалуйста, подавай жалобу обоснованно и по делу — администрация"
        " может не принять жалобу без веских оснований.\n\n"
        "Прикрепи <b>скриншот</b> (если он есть) и опиши суть ситуации, либо"
        " просто отправь <b>текстовое описание</b> проблемы.",
        reply_markup=cancel_kb(),
        parse_mode="HTML",
    )

  @dp.message(ComplaintForm.waiting_details)
  async def process_details(message: Message, state: FSMContext) -> None:
    if not message.from_user:
      return

    details_text = (message.caption or message.text or "").strip()
    photo_id = message.photo[-1].file_id if message.photo else None

    if not details_text and not photo_id:
      await message.answer(
          "Нужно написать суть жалобы или прикрепить скриншот.",
          reply_markup=cancel_kb(),
      )
      return

    fsm_data = await state.get_data()
    target_raw: str = fsm_data.get("target_raw", "")
    target_role: str = fsm_data.get("target_role", "Роль не указана")
    await state.clear()

    data = load_data()
    upsert_user_from_message(data, message)

    matched_uid = find_user_id_by_username(data, target_raw)
    if matched_uid:
      target_key = f"uid:{matched_uid}"
      if (
          target_role != "Роль не указана"
          and not data["users"][matched_uid].get("role")
      ):
        data["users"][matched_uid]["role"] = target_role
      target_username = data["users"][matched_uid].get("username") or target_raw
    else:
      clean_nick = target_raw.lstrip("@").lower() or "unknown"
      target_key = f"nick:{clean_nick}"
      target_username = target_raw

    cid = int(data["next_complaint_id"])
    data["next_complaint_id"] = cid + 1

    reporter_uid = message.from_user.id
    reporter_username = (
        f"@{message.from_user.username}" if message.from_user.username else "без юза"
    )
    reporter_name = message.from_user.full_name

    complaint_record = {
        "id": cid,
        "reporter_id": reporter_uid,
        "reporter_username": reporter_username,
        "reporter_name": reporter_name,
        "target_key": target_key,
        "target_user_id": matched_uid,
        "target_username": target_username,
        "target_role": target_role,
        "details": details_text or "(без текстового описания)",
        "photo_id": photo_id,
        "status": "pending",
        "reject_reason": None,
        "admin_message_id": None,
    }
    data["complaints"][str(cid)] = complaint_record
    save_data(data)

    uid_line = f" (ID: <code>{matched_uid}</code>)" if matched_uid else ""
    admin_text = (
        "🚨 <b>Новая жалоба</b>\n"
        f"<b>От кого:</b> {reporter_name} ({reporter_username}, ID:"
        f" <code>{reporter_uid}</code>)\n"
        f"<b>На кого:</b> {target_username} | <b>Роль:</b>"
        f" {target_role}{uid_line}\n"
        f"<b>Суть:</b> {complaint_record['details']}"
    )

    if photo_id:
      sent_admin_msg = await bot.send_photo(
          chat_id=admin_chat_id,
          photo=photo_id,
          caption=admin_text,
          reply_markup=admin_decision_kb(cid),
          parse_mode="HTML",
      )
    else:
      sent_admin_msg = await bot.send_message(
          chat_id=admin_chat_id,
          text=admin_text,
          reply_markup=admin_decision_kb(cid),
          parse_mode="HTML",
      )

    data = load_data()
    data["complaints"][str(cid)]["admin_message_id"] = sent_admin_msg.message_id
    save_data(data)

    await message.answer(
        "📩 Твоя жалоба отправлена администрации и находится на рассмотрении."
        " Как только решение будет принято, я напишу тебе сюда.",
        reply_markup=main_menu_kb(),
    )

  @dp.callback_query(F.data.startswith("cmp_approve:"))
  async def cb_approve(callback: CallbackQuery) -> None:
    if not callback.message or not callback.from_user:
      return
    cid_str = callback.data.split(":", 1)[1]
    data = load_data()
    c = data["complaints"].get(cid_str)
    if not c:
      await callback.answer("Жалоба не найдена", show_alert=True)
      return

    c["status"] = "approved"
    save_data(data)

    updated_caption = (
        f"{callback.message.caption or callback.message.text or ''}\n\n"
        f"✅ <b>Одобрено</b> ({callback.from_user.full_name})"
    )
    if callback.message.photo:
      await callback.message.edit_caption(
          caption=updated_caption,
          reply_markup=admin_approved_kb(int(cid_str)),
          parse_mode="HTML",
      )
    else:
      await callback.message.edit_text(
          text=updated_caption,
          reply_markup=admin_approved_kb(int(cid_str)),
          parse_mode="HTML",
      )

    await sync_pinned_message(bot, data, admin_chat_id)

    try:
      await bot.send_message(
          chat_id=int(c["reporter_id"]),
          text="✅ Твоя жалоба одобрена администрацией.",
      )
    except Exception:
      pass

    await callback.answer("Жалоба одобрена и добавлена в список")

  @dp.callback_query(F.data.startswith("cmp_revoke:"))
  async def cb_revoke(callback: CallbackQuery) -> None:
    if not callback.message or not callback.from_user:
      return
    cid_str = callback.data.split(":", 1)[1]
    data = load_data()
    c = data["complaints"].get(cid_str)
    if not c:
      await callback.answer("Жалоба не найдена", show_alert=True)
      return

    c["status"] = "revoked"
    save_data(data)

    updated_caption = (
        f"{callback.message.caption or callback.message.text or ''}\n\n"
        f"↩️ <b>Одобрение отозвано</b> ({callback.from_user.full_name})"
    )
    if callback.message.photo:
      await callback.message.edit_caption(
          caption=updated_caption, reply_markup=None, parse_mode="HTML"
      )
    else:
      await callback.message.edit_text(
          text=updated_caption, reply_markup=None, parse_mode="HTML"
      )

    await sync_pinned_message(bot, data, admin_chat_id)
    await callback.answer("Одобрение отозвано, список обновлён")

  @dp.callback_query(F.data.startswith("cmp_purge:"))
  async def cb_purge_user(callback: CallbackQuery) -> None:
    if not callback.message or not callback.from_user:
      return
    target_key = callback.data.split(":", 1)[1]
    data = load_data()
    purge_target_from_list(data, target_key)
    save_data(data)
    await sync_pinned_message(bot, data, admin_chat_id)

    await callback.message.edit_text(
        f"🗑 Участник удалён из списка жалоб ({callback.from_user.full_name})."
    )
    await callback.answer("Удалено из списка")

  @dp.callback_query(F.data.startswith("cmp_reject:"))
  async def cb_reject_start(callback: CallbackQuery) -> None:
    if not callback.message or not callback.from_user:
      return
    cid_str = callback.data.split(":", 1)[1]
    data = load_data()
    if cid_str not in data["complaints"]:
      await callback.answer("Жалоба не найдена", show_alert=True)
      return

    data["pending_rejects"][str(callback.from_user.id)] = int(cid_str)
    save_data(data)

    await callback.message.reply(
        "✏️ Напиши причину отклонения жалобы или нажми кнопку ниже, чтобы"
        " отклонить без комментария.",
        reply_markup=skip_reason_kb(int(cid_str)),
    )
    await callback.answer()

  @dp.callback_query(F.data.startswith("cmp_skip_reason:"))
  async def cb_skip_reason(callback: CallbackQuery) -> None:
    if not callback.message or not callback.from_user:
      return
    cid_str = callback.data.split(":", 1)[1]
    data = load_data()
    c = data["complaints"].get(cid_str)
    if not c:
      await callback.answer("Жалоба не найдена", show_alert=True)
      return

    c["status"] = "rejected"
    c["reject_reason"] = None
    data["pending_rejects"].pop(str(callback.from_user.id), None)
    save_data(data)

    try:
      await bot.send_message(
          chat_id=int(c["reporter_id"]),
          text="❌ Твоя жалоба отклонена администрацией.",
      )
    except Exception:
      pass

    await callback.message.edit_text("❌ Жалоба отклонена без указания причины.")
    await callback.answer()

  @dp.chat_member()
  async def on_chat_member_update(event: types.ChatMemberUpdated) -> None:
    if flood_chat_id and event.chat.id != flood_chat_id:
      return
    user = event.new_chat_member.user
    if user.is_bot:
      return

    old_status = event.old_chat_member.status
    new_status = event.new_chat_member.status
    left_statuses = {"left", "kicked"}

    data = load_data()
    uid = str(user.id)
    udata = data["users"].get(
        uid, {"username": None, "full_name": "", "role": None, "left": False}
    )
    udata["username"] = f"@{user.username}" if user.username else None
    udata["full_name"] = user.full_name or ""

    just_left = False
    if old_status not in left_statuses and new_status in left_statuses:
      udata["left"] = True
      just_left = True
    elif old_status in left_statuses and new_status not in left_statuses:
      udata["left"] = False

    data["users"][uid] = udata
    save_data(data)

    counts = get_approved_counts_by_target(data)
    active_key = next(
        (
            c.get("target_key")
            for c in data["complaints"].values()
            if c.get("target_user_id") == uid
            and counts.get(c.get("target_key"), 0) > 0
        ),
        None,
    )
    if active_key and just_left:
      display_name = udata["username"] or udata["full_name"] or uid
      await bot.send_message(
          chat_id=admin_chat_id,
          text=(
              f"🚪 Участник <b>{display_name}</b> вышел из чата и есть в списке"
              " жалоб. Удалить его из списка?"
          ),
          reply_markup=remove_user_kb(active_key),
          parse_mode="HTML",
      )

  @dp.message()
  async def on_any_message(message: Message) -> None:
    if not message.from_user or message.from_user.is_bot:
      return

    data = load_data()
    uid = str(message.from_user.id)
    prev_username = data["users"].get(uid, {}).get("username")
    upsert_user_from_message(data, message)
    new_username = data["users"][uid].get("username")

    # 1. Если админ вводит причину отклонения жалобы
    if (
        message.chat.id == admin_chat_id
        and uid in data["pending_rejects"]
        and message.text
    ):
      cid_str = str(data["pending_rejects"].pop(uid))
      c = data["complaints"].get(cid_str)
      reason = message.text.strip()
      if c:
        c["status"] = "rejected"
        c["reject_reason"] = reason
        save_data(data)
        try:
          await bot.send_message(
              chat_id=int(c["reporter_id"]),
              text=(
                  "❌ Твоя жалоба отклонена администрацией.\n"
                  f"Причина: {reason}"
              ),
          )
        except Exception:
          pass
        await message.reply("❌ Жалоба отклонена, причина отправлена автору.")
      else:
        save_data(data)
      return

    # 2. Проверка смены роли через "+ ник роль" в чате флуда
    is_flood_msg = (
        (flood_chat_id and message.chat.id == flood_chat_id)
        or (
            not flood_chat_id
            and message.chat.id != admin_chat_id
            and message.chat.type != "private"
        )
    )
    role_updated = False
    if is_flood_msg and message.text:
      parsed = parse_plus_role_command(message.text)
      if parsed:
        _, new_role = parsed
        data["users"][uid]["role"] = new_role
        counts = get_approved_counts_by_target(data)
        for c in data["complaints"].values():
          if (
              c.get("target_user_id") == uid
              and counts.get(c.get("target_key"), 0) > 0
          ):
            c["target_role"] = new_role
            role_updated = True

    # 3. Если сменился @username у человека, который есть в списке жалоб
    username_updated = False
    if prev_username != new_username:
      counts = get_approved_counts_by_target(data)
      for c in data["complaints"].values():
        if (
            c.get("target_user_id") == uid
            and counts.get(c.get("target_key"), 0) > 0
        ):
          c["target_username"] = new_username or c.get("target_username")
          username_updated = True

    save_data(data)

    if role_updated or username_updated:
      await sync_pinned_message(bot, data, admin_chat_id)

    if (
        message.chat.type == "private"
        and message.text
        and message.text.endswith("(скоро)")
    ):
      await message.answer(
          "Этот раздел ещё дорабатывается — сейчас настраиваем жалобы."
      )


if __name__ == "__main__":
  asyncio.run(run_bot())
