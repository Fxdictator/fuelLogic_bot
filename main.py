from datetime import datetime, timedelta
import os
import sqlite3
from apscheduler.schedulers.background import BackgroundScheduler
from dotenv import load_dotenv
import telebot
from telebot import types
from telebot.types import BotCommand

# --- 1. Load Secrets ---
load_dotenv()
TOKEN = os.getenv("BOT_TOKEN")
ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID")
GROUP_CHAT_ID = os.getenv("GROUP_CHAT_ID")

bot = telebot.TeleBot(TOKEN)

user_data = {}

# --- 2. Database Setup ---
data_dir = os.getenv("DATA_DIR", "/app/data")
os.makedirs(data_dir, exist_ok=True)
db_path = os.path.join(data_dir, "fuel_tracker.db")

conn = sqlite3.connect(db_path, check_same_thread=False)
cursor = conn.cursor()

cursor.execute("""CREATE TABLE IF NOT EXISTS records
                  (id INTEGER PRIMARY KEY AUTOINCREMENT,
                   car TEXT,
                   driver TEXT,
                   liters REAL,
                   fill_date TEXT)""")

cursor.execute("""CREATE TABLE IF NOT EXISTS cars
                  (name TEXT PRIMARY KEY,
                   max_liters REAL NOT NULL,
                   parity TEXT NOT NULL)""")
conn.commit()


def get_all_cars():
  """Returns dict: {car_name: {"max_liters": float, "parity": "odd"|"even"}}"""
  cursor.execute("SELECT name, max_liters, parity FROM cars ORDER BY name ASC")
  rows = cursor.fetchall()
  return {
      name: {"max_liters": float(max_liters), "parity": parity.lower()}
      for name, max_liters, parity in rows
  }


def seed_default_cars():
  if get_all_cars():
    return
  defaults = [
      ("VW Blue", 35, "odd"),
      ("VW GRAY", 35, "odd"),
      ("570", 45, "even"),
      ("Travo", 45, "even"),
  ]
  cursor.executemany(
      "INSERT OR IGNORE INTO cars (name, max_liters, parity) VALUES (?, ?, ?)",
      defaults,
  )
  conn.commit()


seed_default_cars()


def is_authorized_admin(message):
  if not ADMIN_CHAT_ID:
    return True
  return str(message.chat.id) == str(ADMIN_CHAT_ID) or str(
      message.from_user.id
  ) == str(ADMIN_CHAT_ID)


def format_car_list_markdown(cars):
  if not cars:
    return "_No cars configured yet. Use /addcar to add one._"
  lines = []
  for name, info in cars.items():
    liters_str = f"{info['max_liters']:g}"
    lines.append(f"- {name} ({info['parity'].capitalize()}): {liters_str}L")
  return "\n".join(lines)


# --- 3. The Core Math (7-Day Cycle / Day 8 Reset) ---
def get_car_state(car):
  cursor.execute(
      "SELECT liters, fill_date FROM records WHERE car=? ORDER BY fill_date"
      " ASC",
      (car,),
  )
  all_fills = cursor.fetchall()

  if not all_fills:
    return {
        "state": "READY",
        "fills": 0,
        "liters": 0.0,
        "reset_time": None,
        "last_reset": None,
    }

  cycle_start = None
  cycle_fills = 0
  cycle_liters = 0.0

  for fill in all_fills:
    fill_liters = float(fill[0])
    fill_date = datetime.fromisoformat(fill[1])

    if cycle_start is None or fill_date >= (cycle_start + timedelta(days=7)):
      cycle_start = fill_date
      cycle_fills = 1
      cycle_liters = fill_liters
    else:
      cycle_fills += 1
      cycle_liters += fill_liters

  now = datetime.now()
  reset_time = cycle_start + timedelta(days=7)

  if now >= reset_time:
    return {
        "state": "READY",
        "fills": 0,
        "liters": 0.0,
        "reset_time": None,
        "last_reset": reset_time,
    }
  else:
    return {
        "state": "ACTIVE",
        "fills": cycle_fills,
        "liters": cycle_liters,
        "reset_time": reset_time,
        "last_reset": None,
    }


# --- 4. The Smart Dispatcher (APScheduler) ---
def weekly_backup():
  if not ADMIN_CHAT_ID:
    return
  try:
    with open(db_path, "rb") as db_file:
      caption = (
          f"🛡️ Weekly Database Backup: {datetime.now().strftime('%Y-%m-%d')}"
      )
      bot.send_document(ADMIN_CHAT_ID, db_file, caption=caption)
  except Exception as e:
    bot.send_message(ADMIN_CHAT_ID, f"⚠️ Backup failed: {e}")


def daily_smart_check():
  if not GROUP_CHAT_ID:
    return

  now = datetime.now()
  tomorrow = now + timedelta(days=1)
  yesterday = now - timedelta(days=1)
  cars = get_all_cars()

  for car, info in cars.items():
    max_liters = info["max_liters"]
    state = get_car_state(car)

    # 1. The 24-Hour Warning
    if state["state"] == "ACTIVE":
      if now < state["reset_time"] <= tomorrow:
        fills_left = 2 - state["fills"]
        liters_left = max_liters - state["liters"]
        if fills_left > 0 and liters_left > 0:
          msg = (
              f"⚠️ *Fuel Reminder:* {car}'s 7-Day Cycle resets tomorrow!\n\n"
              f"You still have {fills_left} fill(s) and {liters_left:g}L left"
              " to claim."
          )
          bot.send_message(GROUP_CHAT_ID, msg, parse_mode="Markdown")

    # 2. The Reset Announcement
    elif state["state"] == "READY" and state["last_reset"]:
      if yesterday < state["last_reset"] <= now:
        msg = (
            f"🔔 *Quota Reset!* The 7-day cycle for *{car}* has officially"
            f" ended. It is ready for a fresh Day 1 ({max_liters:g}L limit)."
        )
        bot.send_message(GROUP_CHAT_ID, msg, parse_mode="Markdown")


scheduler = BackgroundScheduler()
scheduler.add_job(daily_smart_check, "cron", hour=8, minute=0)
scheduler.add_job(
    weekly_backup, "cron", day_of_week="sun", hour=23, minute=50
)
scheduler.start()


# --- 5. Bot Commands ---
@bot.message_handler(commands=["start", "help"])
def send_welcome(message):
  cars = get_all_cars()
  help_text = (
      "🚗 *Family Fuel Tracker Bot*\n"
      "Tracking a 7-Day Limit Cycle.\n\n"
      "⛽ *Commands:*\n"
      "`/check` - 🚦 PRE-CHECK if a car can get petrol today.\n"
      "`/fill` - Log petrol (Interactive menu).\n"
      "`/pastfill` - 🕰️ Log a missed record from a previous day.\n"
      "`/status` - Check all cars' cycle status.\n"
      "`/history` - See recent logs for a car.\n"
      "`/undo` - Deletes your most recent entry.\n"
      "`/addcar` - ➕ Add or update a car (`Name | Liters | odd/even`).\n"
      "`/removecar` - 🗑️ Remove a car from active fleet.\n\n"
      "*Registered Cars:*\n"
      f"{format_car_list_markdown(cars)}"
  )
  bot.reply_to(message, help_text, parse_mode="Markdown")


# --- ADD / UPDATE / REMOVE CAR COMMANDS ---
@bot.message_handler(commands=["addcar"])
def add_car_cmd(message):
  if not is_authorized_admin(message):
    bot.reply_to(message, "⛔ Admin only.")
    return

  raw = message.text.replace("/addcar", "", 1).strip()
  parts = [p.strip() for p in raw.split("|")]
  if len(parts) != 3 or not parts[0]:
    bot.reply_to(
        message,
        "Usage: `/addcar Travo | 45 | even`",
        parse_mode="Markdown",
    )
    return

  name, liters_str, parity = parts[0], parts[1], parts[2].lower()
  if parity not in ("odd", "even"):
    bot.reply_to(
        message, "❌ Parity must be `odd` or `even`.", parse_mode="Markdown"
    )
    return

  try:
    max_liters = float(liters_str)
    if max_liters <= 0:
      raise ValueError()
  except ValueError:
    bot.reply_to(message, "❌ Liters must be a positive number.")
    return

  cursor.execute(
      "INSERT INTO cars (name, max_liters, parity) VALUES (?, ?, ?) "
      "ON CONFLICT(name) DO UPDATE SET"
      " max_liters=excluded.max_liters, parity=excluded.parity",
      (name, max_liters, parity),
  )
  conn.commit()
  bot.reply_to(
      message,
      f"✅ Saved *{name}*: {max_liters:g}L ({parity.upper()})",
      parse_mode="Markdown",
  )


@bot.message_handler(commands=["removecar"])
def remove_car_cmd(message):
  if not is_authorized_admin(message):
    bot.reply_to(message, "⛔ Admin only.")
    return

  name = message.text.replace("/removecar", "", 1).strip()
  if not name:
    bot.reply_to(
        message, "Usage: `/removecar Adventures`", parse_mode="Markdown"
    )
    return

  cursor.execute("DELETE FROM cars WHERE name=?", (name,))
  conn.commit()
  bot.reply_to(
      message,
      f"🗑️ Removed *{name}* from active fleet (past `records` stay intact).",
      parse_mode="Markdown",
  )


# --- CHECK COMMAND ---
@bot.message_handler(commands=["check"])
def check_start(message):
  cars = get_all_cars()
  if not cars:
    bot.reply_to(message, "⚠️ No cars configured yet. Use `/addcar` first.")
    return
  markup = types.ReplyKeyboardMarkup(
      row_width=2, resize_keyboard=True, one_time_keyboard=True
  )
  markup.add(*cars.keys())
  msg = bot.reply_to(
      message, "🚦 Which car do you want to pre-check?", reply_markup=markup
  )
  bot.register_next_step_handler(msg, process_check_step)


def process_check_step(message):
  car = message.text
  cars = get_all_cars()
  markup = types.ReplyKeyboardRemove()
  if car not in cars:
    bot.reply_to(message, "❌ Unrecognized car.", reply_markup=markup)
    return

  today_day = datetime.now().day
  is_today_odd = today_day % 2 != 0
  car_parity = cars[car]["parity"]

  can_fill_date = True
  if car_parity == "odd" and not is_today_odd:
    date_status = (
        f"❌ *Failed:* {car} needs an ODD date, but today is {today_day}"
        " (Even)."
    )
    can_fill_date = False
  elif car_parity == "even" and is_today_odd:
    date_status = (
        f"❌ *Failed:* {car} needs an EVEN date, but today is {today_day}"
        " (Odd)."
    )
    can_fill_date = False
  else:
    date_status = f"✅ *Passed:* Today is a valid {car_parity} date."

  state = get_car_state(car)
  max_liters = cars[car]["max_liters"]
  can_fill_quota = False

  if state["state"] == "READY":
    quota_status = "✅ *Passed:* Cycle is clean! Ready for a new Day 1."
    can_fill_quota = True
    liters_left = max_liters
  else:
    fills_left = 2 - state["fills"]
    liters_left = max_liters - state["liters"]
    if fills_left > 0 and liters_left > 0:
      end_str = state["reset_time"].strftime("%b %d at %I:%M %p")
      quota_status = (
          f"✅ *Passed:* In Active Cycle (resets {end_str}). You have"
          f" {fills_left} fills and {liters_left:g}L left."
      )
      can_fill_quota = True
    else:
      end_str = state["reset_time"].strftime("%b %d at %I:%M %p")
      quota_status = (
          "❌ *Failed:* You used your allowance for this cycle. Resets on"
          f" {end_str}."
      )

  if can_fill_date and can_fill_quota:
    verdict = (
        f"🟢 *YES, YOU ARE GOOD TO GO!* 🟢\nYou can pump up to"
        f" *{liters_left:g}L* today."
    )
  else:
    verdict = (
        f"🔴 *DO NOT GO TO THE STATION!* 🔴\nYou cannot fill {car} today."
    )

  response = (
      f"🚘 *Pre-Check for {car}*\n\n*1. Plate Rule:*\n{date_status}\n\n"
      f"*2. Cycle Rule:*\n{quota_status}\n\n➖➖➖➖➖➖➖➖\n{verdict}"
  )
  bot.reply_to(
      message, response, parse_mode="Markdown", reply_markup=markup
  )


# --- FILL COMMAND ---
@bot.message_handler(commands=["fill"])
def fill_start(message):
  cars = get_all_cars()
  if not cars:
    bot.reply_to(message, "⚠️ No cars configured yet. Use `/addcar` first.")
    return
  markup = types.ReplyKeyboardMarkup(
      row_width=2, resize_keyboard=True, one_time_keyboard=True
  )
  markup.add(*cars.keys())
  msg = bot.reply_to(
      message, "🚗 Which car are you filling up?", reply_markup=markup
  )
  bot.register_next_step_handler(msg, process_car_step)


def process_car_step(message):
  car = message.text
  cars = get_all_cars()
  if car not in cars:
    bot.reply_to(
        message, "❌ Unrecognized car.", reply_markup=types.ReplyKeyboardRemove()
    )
    return

  today_day = datetime.now().day
  is_today_odd = today_day % 2 != 0
  car_parity = cars[car]["parity"]

  if car_parity == "odd" and not is_today_odd:
    bot.reply_to(
        message,
        f"🛑 *STOP!* {car} has an ODD plate, but today is the {today_day}"
        " (Even).",
        parse_mode="Markdown",
        reply_markup=types.ReplyKeyboardRemove(),
    )
    return
  if car_parity == "even" and is_today_odd:
    bot.reply_to(
        message,
        f"🛑 *STOP!* {car} has an EVEN plate, but today is the {today_day}"
        " (Odd).",
        parse_mode="Markdown",
        reply_markup=types.ReplyKeyboardRemove(),
    )
    return

  state = get_car_state(car)
  max_liters = cars[car]["max_liters"]

  if state["state"] == "ACTIVE" and (
      state["fills"] >= 2 or state["liters"] >= max_liters
  ):
    bot.reply_to(
        message,
        f"🚨 *DENIED:* {car} has maxed out its allowance for this cycle."
        f" Resets on {state['reset_time'].strftime('%b %d')}.",
        parse_mode="Markdown",
        reply_markup=types.ReplyKeyboardRemove(),
    )
    return

  chat_id = message.chat.id
  user_data[chat_id] = {"car": car}

  remaining_liters = (
      max_liters if state["state"] == "READY" else max_liters - state["liters"]
  )

  markup = types.ReplyKeyboardMarkup(
      row_width=3, resize_keyboard=True, one_time_keyboard=True
  )
  buttons = []

  for amount in [5, 10, 15, 20, 25, 30, 35, 40, 45]:
    if amount < remaining_liters:
      buttons.append(f"{amount}L")

  markup.add(*buttons)
  markup.add(f"Full Allowance ({remaining_liters:g}L)")
  markup.add("⌨️ Type Custom Amount")

  msg = bot.reply_to(
      message,
      f"⛽ You selected *{car}*.\n\nYou have up to *{remaining_liters:g}L*"
      " available.\nChoose the amount you pumped:",
      parse_mode="Markdown",
      reply_markup=markup,
  )
  bot.register_next_step_handler(msg, process_liters_step)


def process_liters_step(message):
  chat_id = message.chat.id
  if chat_id not in user_data:
    return
  car = user_data[chat_id]["car"]
  cars = get_all_cars()
  if car not in cars:
    bot.reply_to(
        message,
        "⚠️ Car configuration changed. Start over with /fill.",
        reply_markup=types.ReplyKeyboardRemove(),
    )
    del user_data[chat_id]
    return

  text_input = message.text

  if text_input == "⌨️ Type Custom Amount":
    msg = bot.reply_to(
        message,
        "Please type the exact number of liters (e.g., `18.5`):",
        parse_mode="Markdown",
        reply_markup=types.ReplyKeyboardRemove(),
    )
    bot.register_next_step_handler(msg, process_liters_step)
    return

  try:
    if "Full Allowance" in text_input:
      liters = float(text_input.split("(")[1].split("L")[0])
    elif "L" in text_input:
      liters = float(text_input.replace("L", ""))
    else:
      liters = float(text_input)
  except Exception:
    bot.reply_to(
        message,
        "⚠️ Not a valid selection. Start over with /fill.",
        reply_markup=types.ReplyKeyboardRemove(),
    )
    del user_data[chat_id]
    return

  state = get_car_state(car)
  max_liters = cars[car]["max_liters"]
  remaining_liters = (
      max_liters if state["state"] == "READY" else max_liters - state["liters"]
  )

  if state["state"] == "ACTIVE" and liters > remaining_liters:
    bot.reply_to(
        message,
        f"🚨 *DENIED:* Adding {liters:g}L exceeds the limit. You can only add"
        f" *{remaining_liters:g}L*.",
        parse_mode="Markdown",
        reply_markup=types.ReplyKeyboardRemove(),
    )
    del user_data[chat_id]
    return

  user_data[chat_id]["liters"] = liters
  markup = types.ReplyKeyboardMarkup(
      row_width=2, resize_keyboard=True, one_time_keyboard=True
  )
  markup.add("Yes ✅", "No ❌")
  msg = bot.reply_to(
      message,
      f"Double checking:\nLogging *{liters:g}L* for *{car}*.\n\nCorrect?",
      parse_mode="Markdown",
      reply_markup=markup,
  )
  bot.register_next_step_handler(msg, process_confirmation_step)


def process_confirmation_step(message):
  chat_id = message.chat.id
  if chat_id not in user_data:
    return

  if message.text == "Yes ✅":
    car = user_data[chat_id]["car"]
    liters = user_data[chat_id]["liters"]
    driver = (
        message.from_user.first_name.replace("*", "")
        .replace("_", "")
        .replace("`", "")
    )
    now_str = datetime.now().isoformat()

    cursor.execute(
        "INSERT INTO records (car, driver, liters, fill_date) VALUES (?, ?, ?,"
        " ?)",
        (car, driver, liters, now_str),
    )
    conn.commit()

    cars = get_all_cars()
    max_liters = cars.get(car, {}).get("max_liters", liters)
    state = get_car_state(car)
    msg = (
        f"Data added ✅ All good, {driver}!\n\n📊 *{car} Cycle Status:*\n"
        f"State: {state['state']}\nFills: {state['fills']}/2\n"
        f"Liters: {state['liters']:g}/{max_liters:g}L"
    )
    bot.reply_to(
        message,
        msg,
        parse_mode="Markdown",
        reply_markup=types.ReplyKeyboardRemove(),
    )
  else:
    bot.reply_to(
        message, "Canceled! 🛑", reply_markup=types.ReplyKeyboardRemove()
    )

  del user_data[chat_id]


# --- STATUS COMMAND ---
@bot.message_handler(commands=["status"])
def check_status(message):
  cars = get_all_cars()
  if not cars:
    bot.reply_to(message, "⚠️ No cars configured yet. Use `/addcar` first.")
    return

  status_text = "📊 *Current Fleet Status:*\n\n"
  for car, info in cars.items():
    max_liters = info["max_liters"]
    state = get_car_state(car)

    if state["state"] == "READY":
      status_text += f"🟢 *{car}*: READY (Day 1 Available)\n"
    else:
      fills_left = 2 - state["fills"]
      liters_left = max_liters - state["liters"]
      indicator = "🔴" if (fills_left <= 0 or liters_left <= 0) else "🟢"
      status_text += (
          f"{indicator} *{car}*: ACTIVE ({liters_left:g}L left, resets"
          f" {state['reset_time'].strftime('%b %d')})\n"
      )

  bot.reply_to(message, status_text, parse_mode="Markdown")


# --- HISTORY COMMAND ---
@bot.message_handler(commands=["history"])
def history_start(message):
  cars = get_all_cars()
  if not cars:
    bot.reply_to(message, "⚠️ No cars configured yet. Use `/addcar` first.")
    return
  markup = types.ReplyKeyboardMarkup(
      row_width=2, resize_keyboard=True, one_time_keyboard=True
  )
  markup.add(*cars.keys())
  msg = bot.reply_to(
      message, "🔍 Which car's history?", reply_markup=markup
  )
  bot.register_next_step_handler(msg, process_history_step)


def process_history_step(message):
  car = message.text
  cars = get_all_cars()
  markup = types.ReplyKeyboardRemove()
  if car not in cars:
    bot.reply_to(message, "❌ Unrecognized car.", reply_markup=markup)
    return

  cursor.execute(
      "SELECT driver, liters, fill_date FROM records WHERE car=? ORDER BY"
      " fill_date DESC LIMIT 5",
      (car,),
  )
  records = cursor.fetchall()

  if not records:
    bot.reply_to(
        message,
        f"📝 No logs found for *{car}*.",
        parse_mode="Markdown",
        reply_markup=markup,
    )
    return

  hist_text = f"📝 *Last 5 logs for {car}:*\n\n"
  for r in records:
    date_str = datetime.fromisoformat(r[2]).strftime("%b %d at %I:%M %p")
    safe_name = r[0].replace("*", "").replace("_", "")
    hist_text += f"⛽ {float(r[1]):g}L by {safe_name} on {date_str}\n"

  bot.reply_to(
      message, hist_text, parse_mode="Markdown", reply_markup=markup
  )


# --- UNDO COMMAND ---
@bot.message_handler(commands=["undo"])
def undo_last(message):
  driver = (
      message.from_user.first_name.replace("*", "")
      .replace("_", "")
      .replace("`", "")
  )
  cursor.execute(
      "SELECT id, car, liters FROM records WHERE driver=? ORDER BY fill_date"
      " DESC LIMIT 1",
      (driver,),
  )
  record = cursor.fetchone()

  if not record:
    bot.reply_to(message, "⚠️ Couldn't find recent logs from you.")
    return

  cursor.execute("DELETE FROM records WHERE id=?", (record[0],))
  conn.commit()
  bot.reply_to(
      message,
      f"⏪ *Undone!* Deleted your last entry: {float(record[2]):g}L for"
      f" {record[1]}.",
      parse_mode="Markdown",
  )


# --- PAST FILL COMMAND ---
@bot.message_handler(commands=["pastfill"])
def pastfill_start(message):
  cars = get_all_cars()
  if not cars:
    bot.reply_to(message, "⚠️ No cars configured yet. Use `/addcar` first.")
    return
  msg = bot.reply_to(
      message,
      "🕰️ *Log a Past Fill*\n\nPlease type the date you filled the petrol in"
      " `YYYY-MM-DD` format (e.g., `2026-06-25`):",
      parse_mode="Markdown",
  )
  bot.register_next_step_handler(msg, process_past_date)


def process_past_date(message):
  chat_id = message.chat.id
  date_text = message.text.strip()

  try:
    fill_date = datetime.strptime(date_text, "%Y-%m-%d")
    if fill_date > datetime.now():
      bot.reply_to(
          message,
          "❌ You cannot log a future date. Start over with /pastfill.",
      )
      return
  except ValueError:
    bot.reply_to(
        message,
        "❌ Invalid date format. Please use YYYY-MM-DD. Start over with"
        " /pastfill.",
    )
    return

  cars = get_all_cars()
  user_data[chat_id] = {"past_date": fill_date}

  markup = types.ReplyKeyboardMarkup(
      row_width=2, resize_keyboard=True, one_time_keyboard=True
  )
  markup.add(*cars.keys())
  msg = bot.reply_to(
      message, f"Date set to {date_text}. 🚗 Which car did you fill?",
      reply_markup=markup,
  )
  bot.register_next_step_handler(msg, process_past_car)


def process_past_car(message):
  chat_id = message.chat.id
  if chat_id not in user_data:
    return

  car = message.text
  cars = get_all_cars()
  if car not in cars:
    bot.reply_to(
        message,
        "❌ Unrecognized car. Start over with /pastfill.",
        reply_markup=types.ReplyKeyboardRemove(),
    )
    del user_data[chat_id]
    return

  user_data[chat_id]["car"] = car
  msg = bot.reply_to(
      message,
      f"Selected {car}. ⛽ How many liters did you pump? (e.g., `35` or `18.5`)",
      reply_markup=types.ReplyKeyboardRemove(),
  )
  bot.register_next_step_handler(msg, process_past_liters)


def process_past_liters(message):
  chat_id = message.chat.id
  if chat_id not in user_data:
    return

  try:
    liters = float(message.text.replace("L", "").strip())
  except ValueError:
    bot.reply_to(message, "⚠️ Not a valid number. Start over with /pastfill.")
    del user_data[chat_id]
    return

  user_data[chat_id]["liters"] = liters
  car = user_data[chat_id]["car"]
  past_date = user_data[chat_id]["past_date"].strftime("%Y-%m-%d")

  markup = types.ReplyKeyboardMarkup(
      row_width=2, resize_keyboard=True, one_time_keyboard=True
  )
  markup.add("Yes ✅", "No ❌")
  msg = bot.reply_to(
      message,
      f"Double checking past log:\n📅 Date: {past_date}\n🚗 Car: {car}\n⛽"
      f" Liters: {liters:g}L\n\nCorrect?",
      reply_markup=markup,
  )
  bot.register_next_step_handler(msg, process_past_confirmation)


def process_past_confirmation(message):
  chat_id = message.chat.id
  if chat_id not in user_data:
    return

  if message.text == "Yes ✅":
    car = user_data[chat_id]["car"]
    liters = user_data[chat_id]["liters"]

    fill_datetime = user_data[chat_id]["past_date"].replace(
        hour=12, minute=0, second=0
    )
    now_str = fill_datetime.isoformat()

    driver = (
        message.from_user.first_name.replace("*", "")
        .replace("_", "")
        .replace("`", "")
    )

    cursor.execute(
        "INSERT INTO records (car, driver, liters, fill_date) VALUES (?, ?, ?,"
        " ?)",
        (car, driver, liters, now_str),
    )
    conn.commit()

    bot.reply_to(
        message,
        f"Data retroactively added ✅ Thanks, {driver}!",
        reply_markup=types.ReplyKeyboardRemove(),
    )
  else:
    bot.reply_to(
        message, "Canceled! 🛑", reply_markup=types.ReplyKeyboardRemove()
    )

  del user_data[chat_id]


# --- RUN BOT ---
print("Fuel Tracker Bot v6 (Dynamic Fleet) is running...")

bot.set_my_commands([
    BotCommand("check", "🚦 Pre-check if a car can get petrol"),
    BotCommand("fill", "⛽ Log a new petrol fill"),
    BotCommand("pastfill", "🕰️ Log a missed record from a previous day"),
    BotCommand("status", "📊 Check all cars' cycle status"),
    BotCommand("history", "📝 See recent logs for a car"),
    BotCommand("undo", "⏪ Delete your last entry"),
    BotCommand("addcar", "➕ Add or update a car (Admin)"),
    BotCommand("removecar", "🗑️ Remove a car (Admin)"),
    BotCommand("help", "ℹ️ Show instructions"),
])

bot.infinity_polling()