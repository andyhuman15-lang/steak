import os
import sqlite3
import re
from datetime import datetime, timedelta, timezone

from flask import Flask, request, session
from flask_socketio import SocketIO

# 台灣時間設定：VPS 預設是 UTC，取餐時間必須用台灣時間，避免出現已過時間。
TAIWAN_TZ = timezone(timedelta(hours=8))

# 公休日設定：Python weekday() 週一=0、週日=6
CLOSED_WEEKDAY = 6
CLOSED_WEEKDAY_NAME = "週日"

def taiwan_now():
    return datetime.now(TAIWAN_TZ).replace(tzinfo=None)

DB_FILE = "zhong_orders.db"

print("DB PATH =", os.path.abspath(DB_FILE))

app = Flask(__name__)
app.secret_key = "pos123"
socketio = SocketIO(app)

menu = {
    "牛排": 140,
    "豬排": 140,
    "鐵板麵": 60,
    "牛牛雙拼": 230,
    "牛豬雙拼": 230,
    "豬豬雙拼": 230,
    "(單點)牛排": 90,
    "(單點)豬排": 90
}


def db_connect():
    return sqlite3.connect(DB_FILE)


def get_cart():
    if "cart" not in session:
        session["cart"] = []
    return session["cart"]


def init_db():
    conn = db_connect()
    c = conn.cursor()

    c.execute("""
    CREATE TABLE IF NOT EXISTS orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        time TEXT,
        items TEXT,
        note TEXT,
        total INTEGER,
        status TEXT DEFAULT '新單'
    )
    """)

    # 如果舊資料庫沒有 status 欄位，自動補上
    c.execute("PRAGMA table_info(orders)")
    columns = [row[1] for row in c.fetchall()]
    if "status" not in columns:
        c.execute("ALTER TABLE orders ADD COLUMN status TEXT DEFAULT '新單'")

    # 系統設定：接單開關、售完品項
    c.execute("""
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT
    )
    """)

    c.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('accept_orders', '1')")
    c.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('soldout_items', '')")

    conn.commit()
    conn.close()


init_db()


def get_setting(key, default=""):
    conn = db_connect()
    c = conn.cursor()
    c.execute("SELECT value FROM settings WHERE key=?", (key,))
    row = c.fetchone()
    conn.close()
    return row[0] if row else default


def set_setting(key, value):
    conn = db_connect()
    c = conn.cursor()
    c.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))
    conn.commit()
    conn.close()


def is_closed_today():
    return taiwan_now().weekday() == CLOSED_WEEKDAY


def closed_today_message():
    return f"今日{CLOSED_WEEKDAY_NAME}公休，暫不提供點餐。"


def not_accepting_title():
    return "今日公休" if is_closed_today() else "目前暫停接單"


def not_accepting_message():
    return closed_today_message() if is_closed_today() else "店家目前暫停接單，請稍後再試。"


def order_pickup_date(row_or_items):
    """從訂單內容抓出店員預訂日期。沒有預訂日期就視為今天。"""
    items_text = row_or_items[2] if isinstance(row_or_items, (list, tuple)) and len(row_or_items) > 2 else str(row_or_items or "")
    for line in items_text.splitlines():
        line = line.strip()
        if line.startswith("📅 預訂日期："):
            date_text = line.replace("📅 預訂日期：", "").strip()
            try:
                return datetime.strptime(date_text, "%Y-%m-%d").date()
            except:
                return taiwan_now().date()
    return taiwan_now().date()


def is_future_order(row_or_items):
    return order_pickup_date(row_or_items) > taiwan_now().date()


def future_order_block_message(row_or_items):
    d = order_pickup_date(row_or_items).strftime("%Y-%m-%d")
    return f"這張是 {d} 的預訂單，非今天訂單，尚不能製作。"


def is_accepting_orders():
    # 店員端不受公休日影響
    try:
        from flask import request
        staff_paths = ["/staff", "/kitchen", "/close", "/tables"]
        if any(request.path.startswith(p) for p in staff_paths):
            return get_setting("accept_orders", "1") == "1"
    except:
        pass

    return get_setting("accept_orders", "1") == "1" and not is_closed_today()


def set_accepting_orders(enabled):
    set_setting("accept_orders", "1" if enabled else "0")


def get_soldout_items():
    raw = get_setting("soldout_items", "")
    if not raw:
        return set()
    return set(x for x in raw.split("|") if x)


def set_soldout_items(items):
    set_setting("soldout_items", "|".join(sorted(items)))


def is_soldout(name):
    return name in get_soldout_items()


def closed_page(title, message, back_url="/"):
    return f"""
    <style>
        body {{margin:0;font-family:Arial;background-image:url('/static/bg.png');background-size:cover;background-position:center;background-attachment:fixed;}}
    </style>
    <div style="min-height:100vh;display:flex;align-items:center;justify-content:center;padding:20px;">
        <div style="width:90%;max-width:520px;background:rgba(255,255,255,0.94);padding:30px;border-radius:18px;box-shadow:0 4px 15px rgba(0,0,0,0.18);text-align:center;">
            <div style="font-size:60px;">⚠️</div>
            <h1>{title}</h1>
            <p style="font-size:18px;color:#666;line-height:1.6;">{message}</p>
            <a href="{back_url}" style="display:block;padding:18px;margin-top:20px;background:#2196f3;color:white;font-size:20px;border-radius:12px;text-decoration:none;font-weight:bold;">返回</a>
        </div>
    </div>
    """


def is_single_item(name):
    return name in ["(單點)牛排", "(單點)豬排"]


def item_description(name):
    if name in ["牛排", "豬排", "牛牛雙拼", "牛豬雙拼", "豬豬雙拼"]:
        return "有麵有蛋，附紅茶(無糖)、玉米濃湯"
    elif name == "鐵板麵":
        return "有蛋，附紅茶(無糖)、玉米濃湯"
    elif is_single_item(name):
        return "無麵，附紅茶(無糖)、玉米濃湯"
    return ""


def money_extra(item):
    extra = 0
    name = item.get("name", "")

    # 單點牛、單點豬：可以加蛋，但不能加麵
    if item.get("egg") == "1":
        extra += 10

    if not is_single_item(name) and item.get("noodle") == "1":
        extra += 10

    return extra


def normalize_sauce_level(value):
    level_map = {
        "多": "醬多",
        "少": "醬少",
        "正常": "正常",
        "醬多": "醬多",
        "醬少": "醬少"
    }
    return level_map.get(value, "正常")


def order_portion_count(items_text):
    """
    計算一張訂單有幾份餐點。
    例如：牛排 x2、鐵板麵 x1 => 3份
    電話、取餐時間不算。
    """
    if not items_text:
        return 0

    count = 0

    for line in items_text.splitlines():
        line = line.strip()

        if not line:
            continue

        if line.startswith("🕒") or line.startswith("📞"):
            continue

        match = re.search(r"x(\d+)\s*$", line)

        if match:
            count += int(match.group(1))
        else:
            count += 1

    return count


def unfinished_portion_count():
    """
    計算目前未完成訂單的總份數。
    取餐時間會依照份數延後：
    每 4 份 = 一個 20 分鐘時段
    等於每份約 5 分鐘。
    """
    conn = db_connect()
    c = conn.cursor()

    c.execute("""
    SELECT items
    FROM orders
    WHERE status != '已完成' OR status IS NULL
    """)

    rows = c.fetchall()
    conn.close()

    total = 0

    for (items_text,) in rows:
        total += order_portion_count(items_text)

    return total


def cart_portion_count():
    """
    計算目前購物車內有幾份餐點。
    這個會一起算進取餐時間，避免客人一次點很多份還能選現在取餐。
    """
    cart = get_cart()
    total = 0

    for item in cart:
        try:
            total += int(item.get("qty", 1))
        except:
            total += 1

    return total


def unfinished_order_count():
    conn = db_connect()
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM orders WHERE status != '已完成' OR status IS NULL")
    count = c.fetchone()[0] or 0
    conn.close()
    return count


def business_slots():
    today = taiwan_now().date()
    start = datetime.combine(today, datetime.strptime("11:20", "%H:%M").time())
    end = datetime.combine(today, datetime.strptime("19:20", "%H:%M").time())

    slots = []
    current = start
    while current <= end:
        slots.append(current)
        current += timedelta(minutes=20)

    return slots


def current_business_slot_floor(now, slots):
    """
    找出目前時間所在的營業時段起點。
    例如 13:05 會算在 13:00 這一格。
    如果還沒開始營業，就回傳 11:20。
    """
    current = slots[0]

    for slot in slots:
        if slot <= now:
            current = slot
        else:
            break

    return current


def pickup_time_choices():
    now = taiwan_now()

    pending_portions = unfinished_portion_count()
    cart_portions = cart_portion_count()

    # 取餐時間要同時看：
    # 1. 廚房目前未完成份數
    # 2. 這位客人購物車裡準備送出的份數
    #
    # 規則：
    # 每 4 份餐點佔用一個 20 分鐘時段
    # 等於每份約 5 分鐘。
    total_portions_for_time = pending_portions + cart_portions

    full_batches = total_portions_for_time // 4
    delay_minutes = full_batches * 20

    slots = business_slots()
    choices = []

    base_slot = current_business_slot_floor(now, slots)
    earliest_slot = base_slot + timedelta(minutes=delay_minutes)

    # 只有「未完成 + 購物車」合計未滿 4 份時，才允許現在取餐
    # 例如現在 13:00，購物車有 4 份，就不能選現在取餐，只能從 13:20 開始。
    if total_portions_for_time < 4 and slots[0] <= now <= slots[-1]:
        choices.append("現在取餐")

    for slot in slots:
        if slot >= now and slot >= earliest_slot:
            choices.append(slot.strftime("%H:%M"))

    return choices, total_portions_for_time, delay_minutes


def pickup_select_html():
    if not is_accepting_orders():
        return f"""
        <div style="background:#ffebee;padding:15px;border-radius:12px;margin-bottom:12px;color:#c62828;font-weight:bold;text-align:center;">
            {not_accepting_message()}
        </div>
        <input type="hidden" name="pickup_time" value="">
        """

    choices, total_portions_for_time, delay_minutes = pickup_time_choices()

    pending_portions = unfinished_portion_count()
    cart_portions = cart_portion_count()

    if total_portions_for_time >= 4:
        message = f"目前廚房未完成 {pending_portions} 份，加上本次購物車 {cart_portions} 份，共 {total_portions_for_time} 份；每份約 5 分鐘，系統已自動延後可取餐時間。"
    elif total_portions_for_time > 0:
        message = f"目前廚房未完成 {pending_portions} 份，本次購物車 {cart_portions} 份，共 {total_portions_for_time} 份；未滿 4 份仍可選現在取餐。"
    else:
        message = "請選擇客人的取餐時間。"

    if not choices:
        return f"""
        <div style="background:#fff3f3;padding:15px;border-radius:12px;margin-bottom:12px;color:red;font-weight:bold;text-align:center;">
            今日可預約取餐時間已結束，營業時間為 11:20～19:20。
        </div>
        <input type="hidden" name="pickup_time" value="">
        """

    options = '<option value="">請選擇取餐時間</option>'
    for choice in choices:
        options += f'<option value="{choice}">{choice}</option>'

    return f"""
    <div style="background:#fff;padding:15px;border-radius:14px;margin:12px 0;box-shadow:0 2px 8px rgba(0,0,0,0.1);">
        <label style="display:block;font-size:18px;font-weight:bold;margin-bottom:8px;">
            🕒 取餐時間
        </label>
        <div style="font-size:14px;color:#666;margin-bottom:8px;">
            {message}
        </div>
        <select name="pickup_time" required style="
            width:100%;
            padding:16px;
            font-size:20px;
            border-radius:12px;
            border:1px solid #ccc;
            box-sizing:border-box;
        ">
            {options}
        </select>
    </div>
    """


@app.route("/")
def home():
    cart_count = sum(item.get("qty", 0) for item in get_cart())
    accepting = is_accepting_orders()
    soldout_items = get_soldout_items()

    html = f"""
    <style>
    body {{
        margin: 0;
        font-family: Arial;
        background-image: url('/static/bg.png');
        background-size: cover;
        background-position: center;
        background-attachment: fixed;
    }}

    h1 {{
        text-align:center;
        font-size:32px;
        color:#333;
    }}

    .page {{
        background: rgba(255,255,255,0.88);
        max-width: 560px;
        margin: 10px auto;
        padding: 15px;
        border-radius: 18px;
    }}

    .grid {{
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: 12px;
        max-width: 500px;
        margin: auto;
        padding: 10px;
    }}

    .item {{
        background: white;
        padding: 18px;
        border-radius: 16px;
        text-align: center;
        font-size: 22px;
        font-weight: bold;
        text-decoration: none;
        color: black;
        box-shadow: 0 3px 10px rgba(0,0,0,0.15);
        transition: 0.2s;
    }}

    .item:active {{
        transform: scale(0.97);
    }}

    .price {{
        font-size: 18px;
        color: #666;
        margin-top: 8px;
    }}

    .topbtn {{
        display: block;
        margin: 10px auto;
        padding: 18px;
        text-align: center;
        border-radius: 12px;
        font-size: 22px;
        text-decoration: none;
        color: white;
        max-width: 500px;
        font-weight:bold;
    }}
    </style>

    <div class="page">

    <h1>🍔 點餐系統</h1>

    <div style="max-width:500px;margin:auto;">
        <a href="/cart" style="
            display:block;
            margin:10px 0;
            padding:16px;
            text-align:center;
            background:#2196f3;
            color:white;
            font-size:20px;
            font-weight:bold;
            border-radius:12px;
            text-decoration:none;
        ">
            🛒 查看購物車（{cart_count}）
        </a>

        <a href="/check_status" style="
            display:block;
            margin:10px 0;
            padding:16px;
            text-align:center;
            background:#ff9800;
            color:white;
            font-size:20px;
            font-weight:bold;
            border-radius:12px;
            text-decoration:none;
        ">
            📦 查詢訂單狀態
        </a>
    </div>

    {"" if accepting else f"<div style='background:#ffebee;color:#c62828;padding:16px;border-radius:14px;text-align:center;font-size:20px;font-weight:bold;margin:12px auto;max-width:500px;'>🔴 {not_accepting_message()}</div>"}

    <div class="grid">
    """

    for name, price in menu.items():
        soldout = name in soldout_items

        if accepting and not soldout:
            html += f"""
            <a class="item" href="/item/{name}">
                <img src="/static/{name}.JPG" style="
                    width:100%;
                    height:130px;
                    object-fit:cover;
                    border-radius:12px;
                    margin-bottom:10px;
                ">

                🍽 {name}
                <div class="price">${price}</div>
            </a>
            """
        else:
            tag = "售完" if soldout else "暫停接單"
            html += f"""
            <div class="item disabled-item">
                <img src="/static/{name}.JPG" style="
                    width:100%;
                    height:130px;
                    object-fit:cover;
                    border-radius:12px;
                    margin-bottom:10px;
                ">

                🍽 {name}
                <div class="price">${price}</div>
                <div class="tag">{tag}</div>
            </div>
            """

    html += """
    </div>

    </div>
    """

    return html


@app.route("/item/<name>")
def item(name):
    if name not in menu:
        return "沒有這個品項"

    if not is_accepting_orders():
        return closed_page(not_accepting_title(), not_accepting_message())

    if is_soldout(name):
        return closed_page("此品項已售完", f"{name} 目前已售完，請選擇其他品項。")

    price = menu[name]
    beef = "牛" in name
    img = f"/static/{name}.JPG"
    desc = item_description(name)
    single = is_single_item(name)

    return f"""
    <style>
        body {{
            margin:0;
            font-family:Arial;
            background-image:url('/static/bg.png');
            background-size:cover;
            background-position:center;
            background-attachment:fixed;
        }}

        .wrap {{
            max-width:520px;
            margin:auto;
            padding:15px;
        }}

        .card {{
            background:rgba(255,255,255,0.92);
            padding:20px;
            border-radius:18px;
            box-shadow:0 4px 15px rgba(0,0,0,0.15);
            backdrop-filter:blur(3px);
        }}

        h1 {{
            text-align:center;
            font-size:30px;
            margin-bottom:5px;
            color:#333;
        }}

        .price {{
            text-align:center;
            font-size:22px;
            color:#666;
            margin-bottom:15px;
            font-weight:bold;
        }}

        .desc {{
            background:#fff3cd;
            color:#8a4b00;
            padding:14px;
            border-radius:14px;
            font-size:18px;
            font-weight:bold;
            text-align:center;
            margin-bottom:15px;
            line-height:1.5;
        }}

        img {{
            width:100%;
            height:220px;
            object-fit:cover;
            border-radius:14px;
            margin-bottom:15px;
            box-shadow:0 2px 10px rgba(0,0,0,0.15);
        }}

        label {{
            font-size:18px;
            font-weight:bold;
            color:#333;
        }}

        input, select, textarea {{
            width:100%;
            padding:14px;
            font-size:18px;
            margin-top:6px;
            margin-bottom:14px;
            border-radius:12px;
            border:1px solid #ccc;
            box-sizing:border-box;
            background:#fff;
        }}

        textarea {{
            height:90px;
            resize:none;
        }}

        button {{
            width:100%;
            padding:18px;
            font-size:22px;
            background:#ff6600;
            color:white;
            border:none;
            border-radius:14px;
            font-weight:bold;
            box-shadow:0 3px 10px rgba(0,0,0,0.2);
        }}

        button:active {{
            transform:scale(0.98);
        }}

        .back {{
            display:block;
            text-align:center;
            margin-top:15px;
            padding:14px;
            background:#2196f3;
            color:white;
            text-decoration:none;
            border-radius:12px;
            font-size:18px;
            font-weight:bold;
        }}
    </style>

    <div class="wrap">
        <div class="card">
            <img src="{img}">

            <h1>{name}</h1>
            <div class="price">💰 ${price}</div>
            <div class="desc">🍽 {desc}</div>

            <form action="/cart/add" method="post">
                <input type="hidden" name="name" value="{name}">
                <input type="hidden" name="price" value="{price}">

                <label>數量</label>
                <input type="number" name="qty" value="1" min="1">

                {"<label>加麵</label><select name='noodle'><option value='0' selected>(預設)不要</option><option value='1'>+麵 (+10)</option></select>" if not single else "<input type='hidden' name='noodle' value='0'>"}

                <label>加蛋</label>
                <select name="egg">
                    <option value="0" selected>(預設)不要</option>
                    <option value="1">+蛋 (+10)</option>
                </select>

                <label>醬料</label>
                <select name="sauce">
                    <option value="黑胡椒" selected>(預設)黑胡椒</option>
                    <option value="蘑菇">蘑菇</option>
                    <option value="綜合">綜合</option>
                </select>

                <label>醬量</label>
                <select name="sauce_level">
                    <option value="正常" selected>(預設)正常</option>
                    <option value="多">多</option>
                    <option value="少">少</option>
                </select>

                <label>辣醬 / 番茄醬</label>
                <select name="extra_sauce">
                    <option value="不要" selected>(預設)不要</option>
                    <option value="辣醬">辣醬</option>
                    <option value="番茄醬">番茄醬</option>
                </select>

                {"<label>熟度</label><select name='done'><option value='正常' selected>(預設)正常</option><option value='5分'>5分</option><option value='7分'>7分</option><option value='全熟'>全熟</option></select>" if beef else ""}

                <label>特殊需求</label>
                <textarea name="note" placeholder="例如：不要洋蔥、蛋全熟"></textarea>

                <button type="submit">🛒 加入購物車</button>
            </form>

            <a class="back" href="/">← 回首頁</a>
        </div>
    </div>
    """


@app.route("/add", methods=["POST"])
def add():
    if not is_accepting_orders():
        return closed_page(not_accepting_title(), not_accepting_message())

    # 保留舊版直接送單功能；目前主要流程是 /cart/add
    name = request.form["name"]
    price = int(request.form["price"])
    qty = int(request.form["qty"])
    egg = request.form.get("egg") == "1"
    noodle = request.form.get("noodle") == "1"
    sauce = request.form.get("sauce")
    sauce_level = normalize_sauce_level(request.form.get("sauce_level"))
    note = request.form.get("note", "").strip()
    done = request.form.get("done")

    items = []
    total = 0

    for _ in range(qty):
        text = name
        item_price = price

        if egg:
            text += " +蛋"
            item_price += 10

        if noodle:
            text += " +麵"
            item_price += 10

        text += f" | 醬:<span style='color:red'>{sauce}({sauce_level})</span>"

        if done:
            text += f" | 熟度:{done}"

        if note:
            text += f" | 備註:{note}"

        items.append(text)
        total += item_price

    conn = db_connect()
    c = conn.cursor()

    c.execute("""
    INSERT INTO orders (time, items, note, total)
    VALUES (?, ?, ?, ?)
    """, (
        taiwan_now().strftime("%Y-%m-%d %H:%M:%S"),
        "\n".join(items),
        note,
        total
    ))

    conn.commit()
    conn.close()
    socketio.emit("new_order", {"msg": "new"})

    return f"""
    <style>
        body {{
            margin:0;
            font-family:Arial;
            background-image:url('/static/bg.png');
            background-size:cover;
            background-position:center;
            background-attachment:fixed;
        }}
        .box {{
            max-width:500px;
            margin:80px auto;
            background:rgba(255,255,255,0.92);
            padding:30px;
            border-radius:18px;
            text-align:center;
            box-shadow:0 4px 15px rgba(0,0,0,0.18);
        }}
        .total {{
            font-size:34px;
            color:green;
            font-weight:bold;
            margin:20px 0;
        }}
        a {{
            display:block;
            padding:18px;
            margin-top:12px;
            border-radius:14px;
            text-decoration:none;
            font-size:20px;
            font-weight:bold;
            color:white;
        }}
    </style>
    <div class="box">
        <h1>✅ 訂單成功</h1>
        <div class="total">💰 {total} 元</div>
        <a href="/" style="background:#2196f3;">🍔 繼續點餐</a>
        <a href="/kitchen" style="background:#ff9800;">🍳 查看廚房</a>
    </div>
    """


@app.route("/cart/add", methods=["POST"])
def cart_add_item():
    if not is_accepting_orders():
        return closed_page(not_accepting_title(), not_accepting_message())

    cart = get_cart()

    name = request.form["name"]

    if is_soldout(name):
        return closed_page("此品項已售完", f"{name} 目前已售完，請選擇其他品項。")

    price = int(request.form["price"])
    qty = int(request.form["qty"])

    if is_single_item(name):
        egg_value = request.form.get("egg")
        noodle_value = "0"
    else:
        egg_value = request.form.get("egg")
        noodle_value = request.form.get("noodle")

    item = {
        "name": name,
        "price": price,
        "qty": qty,
        "egg": egg_value,
        "half_egg": request.form.get("half_egg", "0"),
        "noodle": noodle_value,
        "sauce": request.form.get("sauce"),
        "sauce_level": normalize_sauce_level(request.form.get("sauce_level")),
        "extra_sauce": request.form.get("extra_sauce", "不要"),
        "done": request.form.get("done"),
        "note": request.form.get("note", "").strip()
    }

    cart.append(item)
    session["cart"] = cart

    return """
    <style>
        body {
            margin:0;
            font-family:Arial;
            background-image:url('/static/bg.png');
            background-size:cover;
            background-position:center;
            background-attachment:fixed;
        }
    </style>
    <div style="
        text-align:center;
        padding:30px;
        min-height:100vh;
    ">
        <div style="
            max-width:500px;
            margin:auto;
            background:rgba(255,255,255,0.92);
            padding:30px;
            border-radius:16px;
            box-shadow:0 3px 12px rgba(0,0,0,0.15);
        ">
            <h1 style="font-size:28px;">✅ 已加入購物車</h1>
            <p style="font-size:18px;color:#666;margin:20px 0;">已成功加入，請選擇下一步</p>
            <a href="/cart" style="display:block;padding:18px;margin:10px 0;background:#2196f3;color:white;font-size:20px;border-radius:12px;text-decoration:none;font-weight:bold;">🛒 查看購物車</a>
            <a href="/" style="display:block;padding:18px;margin:10px 0;background:#4caf50;color:white;font-size:20px;border-radius:12px;text-decoration:none;font-weight:bold;">🍔 繼續點餐</a>
        </div>
    </div>
    """


@app.route("/cart")
def cart_view():
    cart = get_cart()

    html = """
    <style>
        body {
            margin:0;
            font-family:Arial;
            background-image:url('/static/bg.png');
            background-size:cover;
            background-position:center;
            background-attachment:fixed;
        }
    </style>
    <div style="max-width:620px;margin:auto;padding:10px;background:rgba(255,255,255,0.90);border-radius:18px;">
    <h1 style="text-align:center;font-size:32px;">🛒 購物車</h1>
    """

    total = 0

    if not cart:
        html += """
        <div style="background:#fff;padding:25px;border-radius:16px;text-align:center;box-shadow:0 2px 8px rgba(0,0,0,0.1);">
            <div style="font-size:60px;">🛒</div>
            <h2>購物車是空的</h2>
            <a href="/" style="display:block;padding:18px;margin-top:20px;background:#2196f3;color:white;border-radius:12px;text-decoration:none;font-size:20px;font-weight:bold;">🍔 返回點餐</a>
        </div>
        </div>
        """
        return html

    for i, item in enumerate(cart):
        extra = money_extra(item)
        subtotal = (item["price"] + extra) * item["qty"]
        total += subtotal

        detail = ""
        if item.get("egg") == "1":
            detail += " +蛋"
        if item.get("half_egg") == "1":
            detail += " +半熟蛋"
        if not is_single_item(item["name"]) and item.get("noodle") == "1":
            detail += " +麵"
        if item.get("sauce"):
            detail += f" 醬:{item['sauce']}({item.get('sauce_level','正常')})"
        if item.get("extra_sauce") and item.get("extra_sauce") != "不要":
            detail += f" | {item.get('extra_sauce')}"
        if item.get("done"):
            detail += f" 熟度:{item['done']}"
        if item.get("note"):
            detail += f" <span style='color:red;font-weight:bold;'>備註:{item['note']}</span>"

        html += f"""
        <div style="
            background:#fff;
            padding:18px;
            margin:12px 0;
            border-radius:14px;
            box-shadow:0 2px 8px rgba(0,0,0,0.1);
            font-size:18px;
        ">
            <h2 style="margin:0 0 10px 0;">{item['name']}</h2>
            <p>單價：{item['price']}　加購：{extra}</p>
            <p style="color:#555;">{detail}</p>

            <div style="margin:10px 0;">
                <a href="/cart/minus/{i}" style="padding:6px 14px;background:#ff9800;color:white;border-radius:8px;text-decoration:none;font-size:18px;">➖</a>
                <span style="font-size:20px;margin:0 12px;font-weight:bold;">{item['qty']}</span>
                <a href="/cart/add/{i}" style="padding:6px 14px;background:#4caf50;color:white;border-radius:8px;text-decoration:none;font-size:18px;">➕</a>
            </div>

            <p><b>小計：{subtotal}</b></p>
            <a href="/cart/remove/{i}" style="display:inline-block;margin-top:10px;padding:8px 14px;background:red;color:white;border-radius:8px;text-decoration:none;">🗑 刪除</a>
        </div>
        """

    pickup_html = pickup_select_html()

    html += f"""
    <hr>
    <h2 style="text-align:center;font-size:26px;">💰 總金額：{total}</h2>

    <form action="/cart/checkout" method="post">

        <div style="
            background:#fff;
            padding:15px;
            border-radius:14px;
            margin:12px 0;
            box-shadow:0 2px 8px rgba(0,0,0,0.1);
        ">
            <label style="
                display:block;
                font-size:18px;
                font-weight:bold;
                margin-bottom:8px;
            ">
                📞 聯絡電話
            </label>

            <input
                type="tel"
                name="phone"
                required
                placeholder="手機或市話，例如：0912345678、0212345678"
                inputmode="tel"
                autocomplete="tel"
                maxlength="15"
                style="
                    width:100%;
                    padding:16px;
                    font-size:20px;
                    border-radius:12px;
                    border:1px solid #ccc;
                    box-sizing:border-box;
                "
            >

            <div style="font-size:14px;color:#666;margin-top:6px;">
                可填手機或市話，例如 0912345678、0212345678；可輸入 - 或空格，系統會自動整理。
            </div>
        </div>

        {pickup_html}

        <button style="width:100%;padding:18px;font-size:20px;background:green;color:white;border:none;border-radius:12px;margin-bottom:10px;font-weight:bold;">
            ✔ 送出到廚房
        </button>
    </form>

    <a href="/" style="display:block;text-align:center;padding:18px;font-size:20px;background:#2196f3;color:white;border-radius:12px;text-decoration:none;font-weight:bold;">🍔 繼續點餐</a>
    </div>
    """

    return html


@app.route("/cart/add/<int:index>")
def cart_add_qty(index):
    cart = get_cart()
    if 0 <= index < len(cart):
        cart[index]["qty"] += 1
    session["cart"] = cart
    return "<script>window.location='/cart'</script>"


@app.route("/cart/minus/<int:index>")
def cart_minus_qty(index):
    cart = get_cart()
    if 0 <= index < len(cart):
        cart[index]["qty"] -= 1
        if cart[index]["qty"] <= 0:
            cart.pop(index)
    session["cart"] = cart
    return "<script>window.location='/cart'</script>"


@app.route("/cart/remove/<int:index>")
def cart_remove_item(index):
    cart = get_cart()
    if 0 <= index < len(cart):
        cart.pop(index)
    session["cart"] = cart
    return "<script>window.location='/cart'</script>"



@app.route("/cart/checkout", methods=["POST"])
def cart_checkout():
    cart = get_cart()

    if not cart:
        return """
        <style>
            body {margin:0;font-family:Arial;background-image:url('/static/bg.png');background-size:cover;background-position:center;background-attachment:fixed;}
        </style>
        <div style="min-height:100vh;display:flex;align-items:center;justify-content:center;">
            <div style="width:90%;max-width:500px;background:rgba(255,255,255,0.92);padding:30px;border-radius:16px;box-shadow:0 3px 12px rgba(0,0,0,0.15);text-align:center;">
                <div style="font-size:60px;">🛒</div>
                <h1>購物車是空的</h1>
                <p style="color:#666;font-size:18px;">請先選擇餐點再進行結帳</p>
                <a href="/" style="display:block;padding:18px;margin-top:20px;background:#2196f3;color:white;font-size:20px;border-radius:12px;text-decoration:none;font-weight:bold;">🍔 返回點餐</a>
            </div>
        </div>
        """

    if not is_accepting_orders():
        return closed_page(not_accepting_title(), not_accepting_message(), "/cart")

    soldout_in_cart = [item["name"] for item in cart if is_soldout(item["name"])]
    if soldout_in_cart:
        names = "、".join(soldout_in_cart)
        return closed_page("購物車有售完品項", f"{names} 已售完，請先刪除後再送出訂單。", "/cart")

    phone = request.form.get("phone", "").strip()
    phone_digits = re.sub(r"\D", "", phone)

    if not phone_digits or len(phone_digits) < 8 or len(phone_digits) > 15:
        return """
        <style>
            body {margin:0;font-family:Arial;background-image:url('/static/bg.png');background-size:cover;background-position:center;background-attachment:fixed;}
        </style>
        <div style="min-height:100vh;display:flex;align-items:center;justify-content:center;">
            <div style="width:90%;max-width:500px;background:rgba(255,255,255,0.92);padding:30px;border-radius:16px;box-shadow:0 3px 12px rgba(0,0,0,0.15);text-align:center;">
                <div style="font-size:50px;">📞</div>
                <h1>請填寫正確電話</h1>
                <p style="color:#666;font-size:18px;">可填手機或市話，例如 0912345678、0212345678。請至少輸入 8 位數字。</p>
                <a href="/cart" style="display:block;padding:18px;margin-top:20px;background:#2196f3;color:white;font-size:20px;border-radius:12px;text-decoration:none;font-weight:bold;">返回購物車</a>
            </div>
        </div>
        """

    pickup_time = request.form.get("pickup_time", "").strip()
    valid_pickup_times, _, _ = pickup_time_choices()

    if not pickup_time or pickup_time not in valid_pickup_times:
        return """
        <style>
            body {margin:0;font-family:Arial;background-image:url('/static/bg.png');background-size:cover;background-position:center;background-attachment:fixed;}
        </style>
        <div style="min-height:100vh;display:flex;align-items:center;justify-content:center;">
            <div style="width:90%;max-width:500px;background:rgba(255,255,255,0.92);padding:30px;border-radius:16px;box-shadow:0 3px 12px rgba(0,0,0,0.15);text-align:center;">
                <div style="font-size:50px;">🕒</div>
                <h1>請重新選擇取餐時間</h1>
                <p style="color:#666;font-size:18px;">可能是時間已經過了，或目前未完成餐點份數增加，導致最早取餐時間延後。</p>
                <a href="/cart" style="display:block;padding:18px;margin-top:20px;background:#2196f3;color:white;font-size:20px;border-radius:12px;text-decoration:none;font-weight:bold;">返回購物車</a>
            </div>
        </div>
        """

    items = [
        f"📞 電話：{phone_digits}",
        f"🕒 取餐時間：{pickup_time}"
    ]
    note_lines = []
    total = 0

    for item in cart:
        line = item["name"]

        if item.get("egg") == "1":
            line += " +蛋"
        if item.get("half_egg") == "1":
            line += " +半熟蛋"
        if not is_single_item(item["name"]) and item.get("noodle") == "1":
            line += " +麵"
        if item.get("sauce"):
            line += f" | 醬:{item['sauce']}"
        if item.get("sauce_level"):
            line += f"({item['sauce_level']})"
        if item.get("extra_sauce") and item.get("extra_sauce") != "不要":
            line += f" | {item.get('extra_sauce')}"
        if item.get("done"):
            line += f" | 熟度:{item['done']}"
        if item.get("note"):
            line += f" | 備註:{item['note']}"
            note_lines.append(f"{item['name']}：{item['note']}")

        line += f" x{item['qty']}"
        items.append(line)

        item_total = (item["price"] + money_extra(item)) * item["qty"]
        total += item_total

    note_text = "\n".join(note_lines)

    conn = db_connect()
    c = conn.cursor()

    c.execute("""
    INSERT INTO orders (time, items, note, total, status)
    VALUES (?, ?, ?, ?, ?)
    """, (
        taiwan_now().strftime("%Y-%m-%d %H:%M:%S"),
        "\n".join(items),
        note_text,
        total,
        "新單"
    ))

    order_id = c.lastrowid

    conn.commit()
    conn.close()

    session["cart"] = []
    socketio.emit("new_order", {"msg": "new"})

    return f"""
    <style>
        body {{margin:0;font-family:Arial;background-image:url('/static/bg.png');background-size:cover;background-position:center;background-attachment:fixed;}}
    </style>
    <div style="min-height:100vh;display:flex;align-items:center;justify-content:center;">
        <div style="width:90%;max-width:500px;background:rgba(255,255,255,0.92);padding:30px;border-radius:16px;box-shadow:0 3px 12px rgba(0,0,0,0.15);text-align:center;">
            <div style="font-size:50px;">🎉</div>
            <h1 style="font-size:28px;margin:10px 0;">訂單已送出</h1>
            <p style="font-size:18px;color:#666;">廚房已收到訂單</p>

            <div style="background:#fff3cd;padding:14px;border-radius:12px;margin:15px 0;font-size:22px;font-weight:bold;color:#ff9800;">
                🧾 訂單編號：#{order_id}
            </div>

            <div style="font-size:22px;font-weight:bold;color:#1565c0;margin-top:12px;">📞 電話：{phone_digits}</div>
            <div style="font-size:22px;font-weight:bold;color:#ff9800;margin-top:12px;">📅 預訂日期：{taiwan_now().strftime("%Y-%m-%d")}</div>
            <div style="font-size:22px;font-weight:bold;color:#ff9800;margin-top:12px;">🕒 取餐時間：{pickup_time}</div>
            <div style="margin:20px 0;font-size:32px;font-weight:bold;color:green;">💰 {total} 元</div>

            <a href="/status/{order_id}" style="display:block;padding:18px;margin-top:10px;background:#ff9800;color:white;font-size:20px;border-radius:12px;text-decoration:none;font-weight:bold;">
                📦 查看訂單狀態
            </a>

            <a href="/" style="display:block;padding:18px;margin-top:10px;background:#2196f3;color:white;font-size:20px;border-radius:12px;text-decoration:none;font-weight:bold;">
                🍔 繼續點餐
            </a>
        </div>
    </div>
    """



@app.route("/check_status")
def check_status():
    return """
    <style>
        body {
            margin:0;
            font-family:Arial;
            background-image:url('/static/bg.png');
            background-size:cover;
            background-position:center;
            background-attachment:fixed;
        }

        .box {
            max-width:520px;
            margin:60px auto;
            background:rgba(255,255,255,0.94);
            padding:28px;
            border-radius:18px;
            box-shadow:0 4px 15px rgba(0,0,0,0.18);
            text-align:center;
        }

        input {
            width:100%;
            padding:18px;
            font-size:22px;
            border-radius:14px;
            border:1px solid #ccc;
            box-sizing:border-box;
            text-align:center;
            margin:12px 0;
        }

        button, a {
            display:block;
            width:100%;
            box-sizing:border-box;
            padding:18px;
            margin-top:12px;
            border-radius:14px;
            text-decoration:none;
            font-size:20px;
            font-weight:bold;
            color:white;
            border:none;
        }
    </style>

    <div class="box">
        <div style="font-size:58px;">📦</div>
        <h1>查詢訂單狀態</h1>
        <p style="font-size:18px;color:#666;line-height:1.6;">
            可輸入「訂單編號」或「電話號碼」
        </p>

        <input id="queryInput" type="tel" inputmode="tel" placeholder="例如：123 或 0912345678">

        <button onclick="goStatus()" style="background:#ff9800;">
            🔍 查詢狀態
        </button>

        <a href="/" style="background:#2196f3;">
            🍔 回點餐頁
        </a>
    </div>

    <script>
        function goStatus() {
            const q = document.getElementById('queryInput').value.trim();

            if (!q) {
                alert('請輸入訂單編號或電話號碼');
                return;
            }

            window.location.href = '/find_status?q=' + encodeURIComponent(q);
        }

        document.getElementById('queryInput').addEventListener('keydown', function(e) {
            if (e.key === 'Enter') {
                goStatus();
            }
        });
    </script>
    """


@app.route("/find_status")
def find_status():
    q = request.args.get("q", "").strip()
    digits = re.sub(r"\D", "", q)

    if not digits:
        return closed_page("查詢失敗", "請輸入訂單編號或電話號碼。", "/check_status")

    conn = db_connect()
    c = conn.cursor()

    # 6 碼以下優先當作訂單編號；電話通常 8 碼以上
    if len(digits) <= 6:
        c.execute("SELECT * FROM orders WHERE id=?", (int(digits),))
        row = c.fetchone()
        conn.close()

        if row:
            return f"<script>window.location='/status/{row[0]}'</script>"

        return closed_page("找不到訂單", "查不到這個訂單編號，請確認是否輸入正確。", "/check_status")

    # 電話查詢：找 items 裡面的 📞 電話：xxxxxxxx
    today = taiwan_now().strftime("%Y-%m-%d")

    c.execute("""
    SELECT *
    FROM orders
    WHERE items LIKE ?
      AND time LIKE ?
    ORDER BY id DESC
    """, (f"%電話：{digits}%", f"{today}%"))
    rows = c.fetchall()
    conn.close()

    if not rows:
        return closed_page("找不到訂單", "查不到這個電話的訂單，請確認是否輸入正確。", "/check_status")

    # 如果只有一筆，直接進訂單狀態
    if len(rows) == 1:
        return f"<script>window.location='/status/{rows[0][0]}'</script>"

    cards = ""

    for row in rows[:10]:
        status = row[5] if len(row) > 5 and row[5] else "新單"

        if status == "已完成":
            status_color = "green"
            status_text = "✅ 已完成，可以取餐"
        elif status == "製作中":
            status_color = "#2196f3"
            status_text = "🔵 製作中"
        else:
            status_color = "#ff9800"
            status_text = "🟠 已收到訂單"

        pickup_line = ""
        for line in (row[2] or "").splitlines():
            if line.startswith("🕒"):
                pickup_line = line
                break

        cards += f"""
        <a href="/status/{row[0]}" style="
            display:block;
            background:white;
            margin:12px 0;
            padding:16px;
            border-radius:14px;
            text-decoration:none;
            color:#333;
            box-shadow:0 2px 8px rgba(0,0,0,0.12);
            border-left:10px solid {status_color};
        ">
            <div style="font-size:22px;font-weight:bold;">訂單 #{row[0]}</div>
            <div style="font-size:16px;color:#666;margin-top:5px;">{row[1]}</div>
            <div style="font-size:20px;font-weight:bold;color:{status_color};margin-top:8px;">{status_text}</div>
            <div style="font-size:18px;color:#ff9800;margin-top:6px;">{pickup_line}</div>
            <div style="font-size:20px;color:green;font-weight:bold;margin-top:6px;">💰 {row[4]} 元</div>
        </a>
        """

    return f"""
    <style>
        body {{margin:0;font-family:Arial;background-image:url('/static/bg.png');background-size:cover;background-position:center;background-attachment:fixed;}}
    </style>
    <div style="max-width:560px;margin:20px auto;background:rgba(255,255,255,0.94);padding:20px;border-radius:18px;box-shadow:0 4px 15px rgba(0,0,0,0.15);">
        <h1 style="text-align:center;">📦 電話訂單查詢</h1>
        <p style="text-align:center;color:#666;font-size:16px;">找到 {len(rows)} 筆訂單，請選擇要查看的訂單</p>

        {cards}

        <div style="background:#e3f2fd;color:#1565c0;padding:12px;border-radius:12px;text-align:center;font-size:16px;font-weight:bold;margin:12px 0;">
            🔄 此頁每 5 秒自動更新
        </div>

        <a href="/check_status" style="display:block;text-align:center;padding:16px;background:#ff9800;color:white;border-radius:12px;text-decoration:none;font-size:18px;font-weight:bold;">重新查詢</a>
        <a href="/" style="display:block;text-align:center;padding:16px;background:#2196f3;color:white;border-radius:12px;text-decoration:none;font-size:18px;font-weight:bold;margin-top:10px;">回點餐頁</a>
    </div>

    <script src="https://cdn.socket.io/4.7.5/socket.io.min.js"></script>
    <script>
        const socket = io();

        socket.on('kitchen_update', function() {{
            location.reload();
        }});

        socket.on('new_order', function() {{
            location.reload();
        }});

        setInterval(function() {{
            location.reload();
        }}, 5000);
    </script>
    """


@app.route("/status/<int:order_id>")
def order_status(order_id):
    conn = db_connect()
    c = conn.cursor()
    c.execute("SELECT * FROM orders WHERE id=?", (order_id,))
    row = c.fetchone()
    conn.close()

    if not row:
        return """
        <style>
            body {margin:0;font-family:Arial;background-image:url('/static/bg.png');background-size:cover;background-position:center;background-attachment:fixed;}
        </style>
        <div style="max-width:500px;margin:80px auto;background:rgba(255,255,255,0.92);padding:30px;border-radius:18px;text-align:center;box-shadow:0 4px 15px rgba(0,0,0,0.18);">
            <h1>找不到訂單</h1>
            <a href="/" style="display:block;padding:18px;margin-top:12px;border-radius:14px;text-decoration:none;font-size:20px;font-weight:bold;color:white;background:#2196f3;">回首頁</a>
        </div>
        """

    status = row[5] if len(row) > 5 and row[5] else "新單"

    if status == "已完成":
        status_color = "green"
        status_text = "✅ 已完成，可以取餐"
    elif status == "製作中":
        status_color = "#2196f3"
        status_text = "🔵 製作中"
    else:
        status_color = "#ff9800"
        status_text = "🟠 已收到訂單"

    return f"""
    <style>
        body {{margin:0;font-family:Arial;background-image:url('/static/bg.png');background-size:cover;background-position:center;background-attachment:fixed;}}
    </style>
    <div style="min-height:100vh;padding:20px;">
        <div style="max-width:520px;margin:auto;background:rgba(255,255,255,0.94);padding:25px;border-radius:18px;box-shadow:0 4px 15px rgba(0,0,0,0.15);">
            <h1 style="text-align:center;">📦 訂單狀態</h1>

            <div style="background:#fff3cd;padding:16px;border-radius:14px;text-align:center;font-size:26px;font-weight:bold;color:#ff9800;margin-bottom:12px;">
                訂單 #{row[0]}
            </div>

            <div style="background:{status_color};color:white;padding:16px;border-radius:14px;text-align:center;font-size:24px;font-weight:bold;margin-bottom:12px;">
                {status_text}
            </div>

            <div style="background:white;padding:15px;border-radius:14px;margin-bottom:12px;white-space:pre-line;font-size:18px;">
                {row[2]}
            </div>

            <div style="background:white;padding:15px;border-radius:14px;margin-bottom:12px;font-size:20px;font-weight:bold;color:green;text-align:center;">
                💰 {row[4]} 元
            </div>

            <div style="background:#e3f2fd;color:#1565c0;padding:12px;border-radius:12px;text-align:center;font-size:16px;font-weight:bold;margin-bottom:12px;">
                🔄 此頁會自動更新訂單狀態
            </div>

            <a href="/" style="display:block;text-align:center;padding:18px;background:#2196f3;color:white;border-radius:12px;text-decoration:none;font-size:20px;font-weight:bold;">回點餐頁</a>
        </div>
    </div>

    <script src="https://cdn.socket.io/4.7.5/socket.io.min.js"></script>
    <script>
        const socket = io();

        socket.on('kitchen_update', function() {{
            location.reload();
        }});

        socket.on('new_order', function() {{
            location.reload();
        }});

        // 保險：如果手機網路或 Socket 暫時斷線，每 5 秒也會自動刷新
        setInterval(function() {{
            location.reload();
        }}, 5000);
    </script>
    """



@app.route("/api/order_status/<int:order_id>")
def api_order_status(order_id):
    conn = db_connect()
    c = conn.cursor()
    c.execute("SELECT id, time, items, note, total, status FROM orders WHERE id=?", (order_id,))
    row = c.fetchone()
    conn.close()

    if not row:
        return {"found": False}

    return {
        "found": True,
        "id": row[0],
        "time": row[1],
        "items": row[2],
        "note": row[3],
        "total": row[4],
        "status": row[5] or "新單"
    }


@app.route("/orders")
def orders():
    conn = db_connect()
    c = conn.cursor()
    c.execute("SELECT * FROM orders ORDER BY id DESC")
    data = c.fetchall()
    conn.close()

    html = "<h1 style='text-align:center;'>📋 訂單紀錄</h1>"

    for row in data:
        html += f"""
        <div style="border:1px solid #ccc;margin:10px;padding:10px;border-radius:10px;background:white;">
            <pre>{row[2]}</pre>
            <p>備註：{row[3] or "無"}</p>
            <h2>💰 ${row[4]}</h2>
        </div>
        """

    return html



def parse_sales_from_items(rows):
    sales = {}

    # 長的品項要先比對，避免「牛排」吃掉「牛牛雙拼」
    names = sorted(menu.keys(), key=len, reverse=True)

    for (items_text,) in rows:
        if not items_text:
            continue

        for line in items_text.splitlines():
            if line.startswith("🕒") or line.startswith("📞"):
                continue

            qty = 1
            match = re.search(r"x(\d+)\s*$", line)
            if match:
                qty = int(match.group(1))

            for name in names:
                if line.startswith(name):
                    sales[name] = sales.get(name, 0) + qty
                    break

    return sales



@app.route("/kitchen/delete/<int:order_id>")
def kitchen_delete_order(order_id):
    conn = db_connect()
    c = conn.cursor()
    c.execute("DELETE FROM orders WHERE id=?", (order_id,))
    conn.commit()
    conn.close()

    socketio.emit("kitchen_update", {"msg":"deleted"})

    if request.args.get("ajax") == "1":
        return "ok"

    return "<script>alert('訂單已刪除');window.location='/kitchen';</script>"


@app.route("/report")
def report():
    conn = db_connect()
    c = conn.cursor()

    today = taiwan_now().strftime("%Y-%m-%d")

    c.execute("""
    SELECT SUM(total), COUNT(*)
    FROM orders
    WHERE time LIKE ?
    """, (f"{today}%",))
    data = c.fetchone()

    c.execute("""
    SELECT items
    FROM orders
    WHERE time LIKE ?
    """, (f"{today}%",))
    item_rows = c.fetchall()

    conn.close()

    total = data[0] or 0
    count = data[1] or 0
    sales = parse_sales_from_items(item_rows)

    sales_html = ""
    if sales:
        for name, qty in sorted(sales.items(), key=lambda x: x[1], reverse=True):
            sales_html += f"""
            <div style="display:flex;justify-content:space-between;background:white;margin:8px 0;padding:14px;border-radius:12px;font-size:18px;">
                <span>{name}</span>
                <b>{qty} 份</b>
            </div>
            """
    else:
        sales_html = "<p style='text-align:center;color:#666;'>今天還沒有銷售資料</p>"

    return f"""
    <style>
        body {{margin:0;font-family:Arial;background-image:url('/static/bg.png');background-size:cover;background-position:center;background-attachment:fixed;}}
    </style>
    <div style="max-width:560px;margin:20px auto;background:rgba(255,255,255,0.92);padding:20px;border-radius:18px;box-shadow:0 4px 15px rgba(0,0,0,0.15);">
        <h1 style="text-align:center;">💰 今日營收</h1>

        <div style="background:linear-gradient(135deg,#4caf50,#2e7d32);color:white;padding:25px;border-radius:16px;text-align:center;margin-bottom:15px;">
            <div style="font-size:20px;">總營業額</div>
            <div style="font-size:42px;font-weight:bold;margin:8px 0;">{total} 元</div>
            <div style="font-size:18px;">訂單數：{count}</div>
        </div>

        <h2>🔥 今日熱銷</h2>
        {sales_html}

        <a href="/kitchen" style="display:block;margin-top:15px;padding:15px;background:#ff9800;color:white;border-radius:12px;text-decoration:none;font-size:18px;font-weight:bold;text-align:center;">🍳 回廚房</a>
        <a href="/" style="display:block;margin-top:10px;padding:15px;background:#2196f3;color:white;border-radius:12px;text-decoration:none;font-size:18px;font-weight:bold;text-align:center;">🍔 回首頁</a>
    </div>
    """



# ======================
# 店員端
# ======================
def get_staff_cart():
    if "staff_cart" not in session:
        session["staff_cart"] = []
    return session["staff_cart"]


def staff_nav_html():
    return """
    <div style="display:flex;justify-content:space-around;padding:14px;background:rgba(255,255,255,0.94);position:sticky;top:0;box-shadow:0 2px 10px rgba(0,0,0,0.15);z-index:999;">
        <a href="/staff" style="flex:1;margin:0 5px;padding:14px;background:#4caf50;color:white;border-radius:12px;text-align:center;text-decoration:none;font-weight:bold;">🧑‍🍳 店員點餐</a>
        <a href="/staff/cart" style="flex:1;margin:0 5px;padding:14px;background:#2196f3;color:white;border-radius:12px;text-align:center;text-decoration:none;font-weight:bold;">🛒 購物車</a>
        <a href="/kitchen" style="flex:1;margin:0 5px;padding:14px;background:#ff9800;color:white;border-radius:12px;text-align:center;text-decoration:none;font-weight:bold;">🍳 廚房</a>
    </div>
    """

def staff_pickup_select_html():
    """
    店員端：預設現在取餐，但可以手動選其他時間。
    不要求電話，適合客人電話預約時由店員代點。
    """
    now = taiwan_now()
    slots = business_slots()
    choices = []

    if slots[0] <= now <= slots[-1]:
        choices.append("現在取餐")

    for slot in slots:
        if slot >= now:
            choices.append(slot.strftime("%H:%M"))

    if not choices:
        choices = ["現在取餐"]

    options = ""
    for choice in choices:
        selected = " selected" if choice == "現在取餐" else ""
        options += f'<option value="{choice}"{selected}>{choice}</option>'

    return f"""
    <div style="background:#fff;padding:15px;border-radius:14px;margin:12px 0;box-shadow:0 2px 8px rgba(0,0,0,0.1);">
        <label style="display:block;font-size:18px;font-weight:bold;margin-bottom:8px;">
            🕒 取餐時間
        </label>
        <div style="font-size:14px;color:#666;margin-bottom:8px;">
            店員端預設現在取餐，也可以幫電話客改選指定時間。
        </div>
        <select name="pickup_time" required style="
            width:100%;
            padding:16px;
            font-size:20px;
            border-radius:12px;
            border:1px solid #ccc;
            box-sizing:border-box;
        ">
            {options}
        </select>
    </div>
    """


@app.route("/staff")
def staff_home():
    cart_count = sum(item.get("qty", 0) for item in get_staff_cart())
    accepting = is_accepting_orders()
    soldout_items = get_soldout_items()

    html = f"""
    <style>
    body {{
        margin: 0;
        font-family: Arial;
        background-image: url('/static/bg.png');
        background-size: cover;
        background-position: center;
        background-attachment: fixed;
    }}
    h1 {{ text-align:center;font-size:32px;color:#333; }}
    .page {{ background: rgba(255,255,255,0.88);max-width: 560px;margin: 10px auto;padding: 15px;border-radius: 18px; }}
    .grid {{ display: grid;grid-template-columns: 1fr 1fr;gap: 12px;max-width: 500px;margin: auto;padding: 10px; }}
    .item {{ background: white;padding: 18px;border-radius: 16px;text-align: center;font-size: 22px;font-weight: bold;text-decoration: none;color: black;box-shadow: 0 3px 10px rgba(0,0,0,0.15);transition: 0.2s; }}
    .item:active {{ transform: scale(0.97); }}
    .price {{ font-size: 18px;color: #666;margin-top: 8px; }}
    .tag {{ margin-top:8px;background:red;color:white;padding:6px;border-radius:8px;font-size:16px; }}
    </style>

    {staff_nav_html()}

    <div class="page">
    <h1>🧑‍🍳 店員點餐</h1>

    {"" if accepting else f"<div style='background:#ffebee;color:#c62828;padding:16px;border-radius:14px;text-align:center;font-size:20px;font-weight:bold;margin:12px auto;max-width:500px;'>🔴 {not_accepting_message()}</div>"}

    <div class="grid">
    """

    for name, price in menu.items():
        soldout = name in soldout_items
        if accepting and not soldout:
            html += f"""
            <a class="item" href="/staff/item/{name}">
                <img src="/static/{name}.JPG" style="width:100%;height:130px;object-fit:cover;border-radius:12px;margin-bottom:10px;">
                🍽 {name}
                <div class="price">${price}</div>
            </a>
            """
        else:
            tag = "售完" if soldout else "暫停接單"
            html += f"""
            <div class="item">
                <img src="/static/{name}.JPG" style="width:100%;height:130px;object-fit:cover;border-radius:12px;margin-bottom:10px;">
                🍽 {name}
                <div class="price">${price}</div>
                <div class="tag">{tag}</div>
            </div>
            """

    html += "</div></div>"
    return html


@app.route("/staff/item/<name>")
def staff_item(name):
    if name not in menu:
        return "沒有這個品項"
    if not is_accepting_orders():
        return closed_page("目前暫停接單", "店家目前暫停接單，請稍後再試。", "/staff")
    if is_soldout(name):
        return closed_page("此品項已售完", f"{name} 目前已售完，請選擇其他品項。", "/staff")

    price = menu[name]
    beef = "牛" in name
    img = f"/static/{name}.JPG"
    desc = item_description(name)
    single = is_single_item(name)

    return f"""
    <style>
        body {{margin:0;font-family:Arial;background-image:url('/static/bg.png');background-size:cover;background-position:center;background-attachment:fixed;}}
        .wrap {{max-width:520px;margin:auto;padding:15px;}}
        .card {{background:rgba(255,255,255,0.92);padding:20px;border-radius:18px;box-shadow:0 4px 15px rgba(0,0,0,0.15);backdrop-filter:blur(3px);}}
        h1 {{text-align:center;font-size:30px;margin-bottom:5px;color:#333;}}
        .price {{text-align:center;font-size:22px;color:#666;margin-bottom:15px;font-weight:bold;}}
        .desc {{background:#fff3cd;color:#8a4b00;padding:14px;border-radius:14px;font-size:18px;font-weight:bold;text-align:center;margin-bottom:15px;line-height:1.5;}}
        img {{width:100%;height:220px;object-fit:cover;border-radius:14px;margin-bottom:15px;box-shadow:0 2px 10px rgba(0,0,0,0.15);}}
        label {{font-size:18px;font-weight:bold;color:#333;}}
        input, select, textarea {{width:100%;padding:14px;font-size:18px;margin-top:6px;margin-bottom:14px;border-radius:12px;border:1px solid #ccc;box-sizing:border-box;background:#fff;}}
        textarea {{height:90px;resize:none;}}
        button {{width:100%;padding:18px;font-size:22px;background:#ff6600;color:white;border:none;border-radius:14px;font-weight:bold;box-shadow:0 3px 10px rgba(0,0,0,0.2);}}
        button:active {{transform:scale(0.98);}}
        .back {{display:block;text-align:center;margin-top:15px;padding:14px;background:#2196f3;color:white;text-decoration:none;border-radius:12px;font-size:18px;font-weight:bold;}}
    </style>

    {staff_nav_html()}

    <div class="wrap"><div class="card">
        <img src="{img}">
        <h1>{name}</h1>
        <div class="price">💰 ${price}</div>
        <div class="desc">🍽 {desc}</div>

        <form action="/staff/cart/add" method="post">
            <input type="hidden" name="name" value="{name}">
            <input type="hidden" name="price" value="{price}">

            <label>數量</label>
            <input type="number" name="qty" value="1" min="1">

            {"<label>加麵</label><select name='noodle'><option value='0' selected>(預設)不要</option><option value='1'>+麵 (+10)</option></select>" if not single else "<input type='hidden' name='noodle' value='0'>"}

            <label>加蛋</label>
            <select name="egg">
                <option value="0" selected>(預設)不要</option>
                <option value="1">+蛋 (+10)</option>
            </select>

            <label style="display:flex;align-items:center;gap:10px;background:#fff3cd;padding:14px;border-radius:12px;margin-bottom:14px;">
                <input type="checkbox" name="half_egg" value="1" style="width:24px;height:24px;margin:0;">
                <span>半熟蛋（不加錢）</span>
            </label>

            <label>醬料</label>
            <select name="sauce">
                <option value="黑胡椒" selected>(預設)黑胡椒</option>
                <option value="蘑菇">蘑菇</option>
                <option value="綜合">綜合</option>
            </select>

            <label>醬量</label>
            <select name="sauce_level">
                <option value="正常" selected>(預設)正常</option>
                <option value="多">多</option>
                <option value="少">少</option>
            </select>

            <label>辣醬 / 番茄醬</label>
            <select name="extra_sauce">
                <option value="不要" selected>(預設)不要</option>
                <option value="辣醬">辣醬</option>
                <option value="番茄醬">番茄醬</option>
            </select>

            {"<label>熟度</label><select name='done'><option value='正常' selected>(預設)正常</option><option value='5分'>5分</option><option value='7分'>7分</option><option value='全熟'>全熟</option></select>" if beef else ""}

            <label>特殊需求</label>
            <textarea name="note" placeholder="例如：不要洋蔥、蛋全熟"></textarea>

            <button type="submit">🛒 加入店員購物車</button>
        </form>
        <a class="back" href="/staff">← 回店員首頁</a>
    </div></div>
    """


@app.route("/staff/cart/add", methods=["POST"])
def staff_cart_add_item():
    if not is_accepting_orders():
        return closed_page(not_accepting_title(), not_accepting_message(), "/staff")

    cart = get_staff_cart()
    name = request.form["name"]

    if is_soldout(name):
        return closed_page("此品項已售完", f"{name} 目前已售完，請選擇其他品項。", "/staff")

    price = int(request.form["price"])
    qty = int(request.form["qty"])

    item = {
        "name": name,
        "price": price,
        "qty": qty,
        "egg": request.form.get("egg"),
        "half_egg": request.form.get("half_egg", "0"),
        "noodle": "0" if is_single_item(name) else request.form.get("noodle"),
        "sauce": request.form.get("sauce"),
        "sauce_level": normalize_sauce_level(request.form.get("sauce_level")),
        "extra_sauce": request.form.get("extra_sauce", "不要"),
        "done": request.form.get("done"),
        "note": request.form.get("note", "").strip()
    }

    cart.append(item)
    session["staff_cart"] = cart

    # 店員端不用顯示「已加入購物車」頁，按完直接回店員點餐頁
    return "<script>window.location='/staff'</script>"


@app.route("/staff/cart")
def staff_cart_view():
    cart = get_staff_cart()
    html = """
    <style>body {margin:0;font-family:Arial;background-image:url('/static/bg.png');background-size:cover;background-position:center;background-attachment:fixed;}</style>
    """ + staff_nav_html() + """
    <div style="max-width:620px;margin:auto;padding:10px;background:rgba(255,255,255,0.90);border-radius:18px;">
    <h1 style="text-align:center;font-size:32px;">🛒 店員購物車</h1>
    """
    total = 0
    if not cart:
        html += """
        <div style="background:#fff;padding:25px;border-radius:16px;text-align:center;box-shadow:0 2px 8px rgba(0,0,0,0.1);">
            <div style="font-size:60px;">🛒</div>
            <h2>店員購物車是空的</h2>
            <a href="/staff" style="display:block;padding:18px;margin-top:20px;background:#2196f3;color:white;border-radius:12px;text-decoration:none;font-size:20px;font-weight:bold;">🧑‍🍳 返回店員點餐</a>
        </div></div>
        """
        return html

    for i, item in enumerate(cart):
        extra = money_extra(item)
        subtotal = (item["price"] + extra) * item["qty"]
        total += subtotal
        detail = ""
        if item.get("egg") == "1":
            detail += " +蛋"
        if item.get("half_egg") == "1":
            detail += " +半熟蛋"
        if not is_single_item(item["name"]) and item.get("noodle") == "1":
            detail += " +麵"
        if item.get("sauce"):
            detail += f" 醬:{item['sauce']}({item.get('sauce_level','正常')})"
        if item.get("extra_sauce") and item.get("extra_sauce") != "不要":
            detail += f" | {item.get('extra_sauce')}"
        if item.get("done"):
            detail += f" 熟度:{item['done']}"
        if item.get("note"):
            detail += f" <span style='color:red;font-weight:bold;'>備註:{item['note']}</span>"

        html += f"""
        <div style="background:#fff;padding:18px;margin:12px 0;border-radius:14px;box-shadow:0 2px 8px rgba(0,0,0,0.1);font-size:18px;">
            <h2 style="margin:0 0 10px 0;">{item['name']}</h2>
            <p>單價：{item['price']}　加購：{extra}</p>
            <p style="color:#555;">{detail}</p>
            <div style="margin:10px 0;">
                <a href="/staff/cart/minus/{i}" style="padding:6px 14px;background:#ff9800;color:white;border-radius:8px;text-decoration:none;font-size:18px;">➖</a>
                <span style="font-size:20px;margin:0 12px;font-weight:bold;">{item['qty']}</span>
                <a href="/staff/cart/add/{i}" style="padding:6px 14px;background:#4caf50;color:white;border-radius:8px;text-decoration:none;font-size:18px;">➕</a>
            </div>
            <p><b>小計：{subtotal}</b></p>
            <a href="/staff/cart/remove/{i}" style="display:inline-block;margin-top:10px;padding:8px 14px;background:red;color:white;border-radius:8px;text-decoration:none;">🗑 刪除</a>
        </div>
        """

    pickup_html = staff_pickup_select_html()
    staff_date_default = taiwan_now().strftime("%Y-%m-%d")
    staff_date_max = (taiwan_now() + timedelta(days=30)).strftime("%Y-%m-%d")
    staff_time_default = taiwan_now().strftime("%H:%M")
    staff_datetime_html = f"""
    <div style="background:#fff;padding:15px;border-radius:14px;margin:12px 0;box-shadow:0 2px 8px rgba(0,0,0,0.1);border:3px solid #4caf50;">
        <label style="display:block;font-size:18px;font-weight:bold;margin-bottom:8px;">📅 店員預訂日期</label>
        <div style="font-size:14px;color:#666;margin-bottom:8px;">
            接電話預訂明天或未來日期時，在這裡選日期；客人端不會看到這個功能。
        </div>
        <input type="date" name="pickup_date" value="{staff_date_default}" min="{staff_date_default}" max="{staff_date_max}" style="width:100%;padding:16px;font-size:20px;border-radius:12px;border:1px solid #ccc;box-sizing:border-box;margin-bottom:12px;">
        <label style="display:block;font-size:18px;font-weight:bold;margin-bottom:8px;">🕒 店員預訂時間</label>
        <input type="time" name="staff_pickup_time" value="{staff_time_default}" style="width:100%;padding:16px;font-size:20px;border-radius:12px;border:1px solid #ccc;box-sizing:border-box;">
    </div>
    """

    html += f"""
    <hr>
    <h2 style="text-align:center;font-size:26px;">💰 總金額：{total}</h2>
    <form action="/staff/cart/checkout" method="post">
        {staff_datetime_html}
        <details style="background:#fff;padding:12px;border-radius:12px;margin-bottom:12px;">
            <summary style="font-size:16px;font-weight:bold;color:#666;">快速選今日可取餐時段</summary>
            {pickup_html}
        </details>
        <button style="width:100%;padding:18px;font-size:20px;background:green;color:white;border:none;border-radius:12px;margin-bottom:10px;font-weight:bold;">✔ 送出到廚房</button>
    </form>
    <a href="/staff" style="display:block;text-align:center;padding:18px;font-size:20px;background:#2196f3;color:white;border-radius:12px;text-decoration:none;font-weight:bold;">🧑‍🍳 繼續點餐</a>
    </div>
    """
    return html


@app.route("/staff/cart/add/<int:index>")
def staff_cart_add_qty(index):
    cart = get_staff_cart()
    if 0 <= index < len(cart):
        cart[index]["qty"] += 1
    session["staff_cart"] = cart
    return "<script>window.location='/staff/cart'</script>"


@app.route("/staff/cart/minus/<int:index>")
def staff_cart_minus_qty(index):
    cart = get_staff_cart()
    if 0 <= index < len(cart):
        cart[index]["qty"] -= 1
        if cart[index]["qty"] <= 0:
            cart.pop(index)
    session["staff_cart"] = cart
    return "<script>window.location='/staff/cart'</script>"


@app.route("/staff/cart/remove/<int:index>")
def staff_cart_remove_item(index):
    cart = get_staff_cart()
    if 0 <= index < len(cart):
        cart.pop(index)
    session["staff_cart"] = cart
    return "<script>window.location='/staff/cart'</script>"


@app.route("/staff/cart/checkout", methods=["POST"])
def staff_cart_checkout():
    cart = get_staff_cart()
    if not cart:
        return closed_page("購物車是空的", "請先選擇餐點再送出。", "/staff")
    if not is_accepting_orders():
        return closed_page(not_accepting_title(), not_accepting_message(), "/staff/cart")
    soldout_in_cart = [item["name"] for item in cart if is_soldout(item["name"])]
    if soldout_in_cart:
        names = "、".join(soldout_in_cart)
        return closed_page("購物車有售完品項", f"{names} 已售完，請先刪除後再送出訂單。", "/staff/cart")

    pickup_date = request.form.get("pickup_date", taiwan_now().strftime("%Y-%m-%d")).strip() or taiwan_now().strftime("%Y-%m-%d")
    try:
        parsed_pickup_date = datetime.strptime(pickup_date, "%Y-%m-%d").date()
        if parsed_pickup_date < taiwan_now().date():
            pickup_date = taiwan_now().strftime("%Y-%m-%d")
    except:
        pickup_date = taiwan_now().strftime("%Y-%m-%d")

    staff_pickup_time = request.form.get("staff_pickup_time", "").strip()
    quick_pickup_time = request.form.get("pickup_time", "").strip()
    pickup_time = staff_pickup_time or quick_pickup_time or "現在取餐"

    items = ["👤 店員點餐", f"📅 預訂日期：{pickup_date}", f"🕒 取餐時間：{pickup_time}"]
    note_lines = []
    total = 0

    for item in cart:
        line = item["name"]
        if item.get("egg") == "1":
            line += " +蛋"
        if item.get("half_egg") == "1":
            line += " +半熟蛋"
        if not is_single_item(item["name"]) and item.get("noodle") == "1":
            line += " +麵"
        if item.get("sauce"):
            line += f" | 醬:{item['sauce']}"
        if item.get("sauce_level"):
            line += f"({item['sauce_level']})"
        if item.get("extra_sauce") and item.get("extra_sauce") != "不要":
            line += f" | {item.get('extra_sauce')}"
        if item.get("done"):
            line += f" | 熟度:{item['done']}"
        if item.get("note"):
            line += f" | 備註:{item['note']}"
            note_lines.append(f"{item['name']}：{item['note']}")
        line += f" x{item['qty']}"
        items.append(line)
        total += (item["price"] + money_extra(item)) * item["qty"]

    note_text = "\n".join(note_lines)
    conn = db_connect()
    c = conn.cursor()
    c.execute("""
    INSERT INTO orders (time, items, note, total, status)
    VALUES (?, ?, ?, ?, ?)
    """, (
        taiwan_now().strftime("%Y-%m-%d %H:%M:%S"),
        "\n".join(items),
        note_text,
        total,
        "新單"
    ))
    order_id = c.lastrowid
    conn.commit()
    conn.close()

    session["staff_cart"] = []
    # 非今天的預訂單只更新廚房畫面，不觸發新單鈴聲。
    if parsed_pickup_date == taiwan_now().date():
        socketio.emit("new_order", {"msg": "new"})
    else:
        socketio.emit("kitchen_update", {"msg": "future_order"})

    return f"""
    <style>body {{margin:0;font-family:Arial;background-image:url('/static/bg.png');background-size:cover;background-position:center;background-attachment:fixed;}}</style>
    {staff_nav_html()}
    <div style="min-height:100vh;display:flex;align-items:center;justify-content:center;">
        <div style="width:90%;max-width:500px;background:rgba(255,255,255,0.92);padding:30px;border-radius:16px;box-shadow:0 3px 12px rgba(0,0,0,0.15);text-align:center;">
            <div style="font-size:50px;">🎉</div>
            <h1 style="font-size:28px;margin:10px 0;">店員訂單已送出</h1>
            <p style="font-size:18px;color:#666;">廚房已收到訂單</p>
            <div style="background:#fff3cd;padding:14px;border-radius:12px;margin:15px 0;font-size:22px;font-weight:bold;color:#ff9800;">🧾 訂單編號：#{order_id}</div>
            <div style="font-size:22px;font-weight:bold;color:#ff9800;margin-top:12px;">🕒 取餐時間：{pickup_time}</div>
            <div style="margin:20px 0;font-size:32px;font-weight:bold;color:green;">💰 {total} 元</div>
            <a href="/staff" style="display:block;padding:18px;margin-top:10px;background:#2196f3;color:white;font-size:20px;border-radius:12px;text-decoration:none;font-weight:bold;">🧑‍🍳 繼續店員點餐</a>
            <a href="/kitchen" style="display:block;padding:18px;margin-top:10px;background:#ff9800;color:white;font-size:20px;border-radius:12px;text-decoration:none;font-weight:bold;">🍳 前往廚房端</a>
        </div>
    </div>
    """


@app.route("/api/orders")
def api_orders():
    conn = db_connect()
    c = conn.cursor()
    c.execute("SELECT * FROM orders ORDER BY id DESC")
    rows = c.fetchall()
    conn.close()

    return {
        "orders": [
            {
                "id": r[0],
                "time": r[1],
                "items": r[2],
                "note": r[3],
                "total": r[4],
                "status": r[5] if len(r) > 5 else "新單"
            }
            for r in rows
        ]
    }



def kitchen_content_html():
    conn = db_connect()
    c = conn.cursor()

    c.execute("""
    SELECT * FROM orders
    ORDER BY
        CASE
            WHEN status='新單' OR status IS NULL THEN 0
            WHEN status='製作中' THEN 1
            WHEN status='已完成' THEN 2
            ELSE 3
        END ASC,
        id DESC
    """)
    data = c.fetchall()
    conn.close()

    new_orders = []
    making_orders = []
    future_orders = []
    done_orders = []

    for row in data:
        status = row[5] if len(row) > 5 and row[5] else "新單"

        if is_future_order(row) and status != "已完成":
            future_orders.append(row)
        elif status == "已完成":
            done_orders.append(row)
        elif status == "製作中":
            making_orders.append(row)
        else:
            new_orders.append(row)

    def render_card(row):
        order_id = row[0]
        status = row[5] if len(row) > 5 and row[5] else "新單"
        future_order = is_future_order(row) and status != "已完成"
        future_banner = ""
        if future_order:
            future_banner = f"""
            <div style="background:#8e24aa;color:white;font-size:30px;font-weight:bold;padding:18px;border-radius:18px;margin-bottom:14px;text-align:center;line-height:1.5;border:4px solid #4a148c;">
                🔮 非今天預訂單<br>預訂日期：{order_pickup_date(row).strftime('%Y-%m-%d')}<br>尚不能製作、不會響鈴
            </div>
            """

        if future_order:
            color = "#8e24aa"
        elif status == "已完成":
            color = "green"
        elif status == "製作中":
            color = "#2196f3"
        else:
            color = "#ff9800"

        has_note = row[3] and row[3].strip() != ""
        bg = "#f3e5f5" if future_order else ("#fff5f5" if has_note else "#fff")
        border = "#8e24aa" if future_order else ("red" if has_note else color)

        if future_order:
            btn = f"""
            <div style="background:#ede7f6;color:#4a148c;font-size:22px;font-weight:bold;padding:14px;border-radius:14px;border:3px solid #8e24aa;text-align:center;line-height:1.5;">
                🔮 預訂單｜非今天訂單，尚不能製作
            </div>
            """
        elif status == "已完成":
            btn = "<span style='color:green;font-weight:bold;font-size:18px;'>✔ 已完成</span>"
        elif status == "製作中":
            btn = f"""
            <button onclick="markDone({order_id})" style="display:inline-block;padding:12px 18px;background:green;color:white;border:none;border-radius:10px;text-decoration:none;font-size:16px;font-weight:bold;">
                ✔ 完成出餐
            </button>
            """
        else:
            btn = f"""
            <button onclick="markMaking({order_id})" style="display:inline-block;padding:12px 18px;background:#2196f3;color:white;border:none;border-radius:10px;text-decoration:none;font-size:16px;font-weight:bold;margin-right:8px;">
                🔵 開始製作
            </button>

            <button onclick="markDone({order_id})" style="display:inline-block;padding:12px 18px;background:green;color:white;border:none;border-radius:10px;text-decoration:none;font-size:16px;font-weight:bold;">
                ✔ 完成出餐
            </button>
            """

        delete_btn = f"""
        <button onclick="deleteOrder({order_id})" style="display:inline-block;padding:8px 12px;background:#d32f2f;color:white;border:none;border-radius:10px;text-decoration:none;font-size:14px;font-weight:bold;opacity:0.85;">
            🗑 刪除
        </button>
        """

        items_text = row[2] or ""
        lines = items_text.splitlines()
        new_lines = []

        for line in lines:
            if line.startswith("📅"):
                date_style = "background:#ede7f6;color:#4a148c;font-size:34px;font-weight:bold;padding:18px;border-radius:18px;margin:8px 0 14px 0;text-align:center;border:4px solid #8e24aa;" if future_order else "background:#f3e5f5;color:#6a1b9a;font-size:24px;font-weight:bold;padding:14px;border-radius:14px;margin:8px 0 12px 0;text-align:center;border:3px solid #ba68c8;"
                new_lines.append(f"""
                <div style="{date_style}">
                    {line}
                </div>
                """)
            elif line.startswith("👤"):
                # 重要度第 3：店員點餐，只做小標籤
                new_lines.append(f"""
                <div style="display:inline-block;background:#ede7f6;color:#512da8;font-size:15px;font-weight:bold;padding:6px 10px;border-radius:999px;margin:4px 0 6px 0;">
                    {line}
                </div>
                """)
            elif line.startswith("📞"):
                # 重要度第 3：電話縮小，避免搶走餐點視覺
                new_lines.append(f"""
                <div style="display:inline-block;background:#e3f2fd;color:#1565c0;font-size:15px;font-weight:bold;padding:6px 10px;border-radius:999px;margin:4px 0 6px 0;">
                    {line}
                </div>
                """)
            elif line.startswith("🕒"):
                # 重要度第 2：取餐時間中等醒目
                new_lines.append(f"""
                <div style="background:#fff3cd;color:#ff6600;font-size:22px;font-weight:bold;padding:13px;border-radius:14px;margin:8px 0 14px 0;text-align:center;border:2px solid #ffd36a;">
                    {line}
                </div>
                """)
            else:
                # 重要度第 1：餐點最大、最清楚
                new_lines.append(f"""
                <div style="font-size:28px;font-weight:bold;line-height:1.55;color:#111;background:#fff;padding:10px 12px;border-radius:12px;margin:8px 0;white-space:pre-line;">
                    {line}
                </div>
                """)

        items_html = "".join(new_lines)

        note_html = ""
        if row[3] and row[3].strip() != "":
            note_html = f"""
            <div style="background:#ffebee;color:#c62828;font-size:26px;font-weight:bold;line-height:1.5;padding:14px;border-radius:14px;margin:12px 0;border:3px solid #ef5350;white-space:pre-line;">
                ⚠️ 備註：{row[3]}
            </div>
            """
        else:
            note_html = """
            <div style="font-size:14px;color:#999;margin:8px 0;">
                備註：無
            </div>
            """

        return f"""
        <div style="
            background:{bg};
            margin:15px 10px;
            padding:20px;
            border-radius:14px;
            box-shadow:0 2px 8px rgba(0,0,0,0.1);
            border-left:10px solid {border};
        ">
            {future_banner}
            <div style="font-size:15px;color:gray;">訂單 #{order_id} ｜ {row[1]} ｜ {status}</div>
            <hr>

            <div>{items_html}</div>

            {note_html}

            <h2 style="color:#2e7d32;font-size:24px;margin:10px 0;">💰 {row[4]} 元</h2>

            <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;margin-top:14px;">
                <div style="display:flex;gap:10px;flex-wrap:wrap;">
                    {btn}
                </div>

                <div style="margin-left:auto;text-align:right;">
                    {delete_btn}
                </div>
            </div>
        </div>
        """

    html = ""
    html += f"<h2 style='text-align:center;margin-top:10px;'>🟠 今日新單（{len(new_orders)}）</h2>"
    for row in new_orders:
        html += render_card(row)

    html += f"<h2 style='text-align:center;margin-top:20px;color:#8e24aa;font-size:32px;'>🔮 非今天預訂單（{len(future_orders)}）</h2>"
    if future_orders:
        html += "<div style='max-width:900px;margin:8px auto 16px auto;background:#ede7f6;color:#4a148c;padding:16px;border-radius:16px;text-align:center;font-size:22px;font-weight:bold;border:3px solid #8e24aa;'>這區的訂單不是今天，先不要製作，也不會觸發新單鈴聲。</div>"
    for row in future_orders:
        html += render_card(row)

    html += f"<h2 style='text-align:center;margin-top:20px;color:#2196f3;'>🔵 製作中（{len(making_orders)}）</h2>"
    for row in making_orders:
        html += render_card(row)

    html += f"<h2 style='text-align:center;margin-top:20px;color:green;'>✔ 已完成（{len(done_orders)}）</h2>"
    for row in done_orders:
        html += render_card(row)

    return html


@app.route("/kitchen/content")
def kitchen_content():
    return kitchen_content_html()


@app.route("/api/new_order_count")
def api_new_order_count():
    conn = db_connect()
    c = conn.cursor()
    c.execute("SELECT * FROM orders WHERE status='新單' OR status IS NULL")
    rows = c.fetchall()
    conn.close()
    # 非今天的預訂單不計入新單鈴聲提醒。
    count = sum(1 for row in rows if not is_future_order(row))
    return {"count": count}


@app.route("/kitchen")
def kitchen():
    html = """
    <style>
        body {
            margin:0;
            font-family:Arial;
            background-image:url('/static/bg.png');
            background-size:cover;
            background-position:center;
            background-attachment:fixed;
        }

        @keyframes alertFlash {
            0% { background:rgba(255,0,0,0.96); }
            50% { background:rgba(160,0,0,0.96); }
            100% { background:rgba(255,0,0,0.96); }
        }

        #newOrderOverlay {
            display:none;
            position:fixed;
            left:0;
            right:0;
            top:0;
            z-index:99999;
            color:white;
            align-items:center;
            justify-content:center;
            text-align:center;
            animation:alertFlash 0.6s infinite;
            pointer-events:none; /* ✅ 不擋住下面的「開始製作」按鈕 */
            padding:10px;
        }

        #newOrderOverlay .box {
            width:92%;
            max-width:760px;
            padding:14px 16px;
            border:5px solid white;
            border-radius:20px;
            box-shadow:0 0 30px rgba(0,0,0,0.4);
            background:rgba(0,0,0,0.22);
        }

        #newOrderOverlay .title {
            font-size:34px;
            font-weight:bold;
            margin-bottom:6px;
        }

        #newOrderOverlay .count {
            font-size:24px;
            font-weight:bold;
            margin-bottom:6px;
        }

        #newOrderOverlay .hint {
            font-size:16px;
            font-weight:bold;
        }

        body.has-new-order {
            animation: pageFlash 0.8s infinite;
        }

        @keyframes pageFlash {
            0% { box-shadow: inset 0 0 0 9999px rgba(255,0,0,0.10); }
            50% { box-shadow: inset 0 0 0 9999px rgba(255,0,0,0.25); }
            100% { box-shadow: inset 0 0 0 9999px rgba(255,0,0,0.10); }
        }

        #wakeLockStatus {
            max-width:800px;
            margin:8px auto;
            padding:10px;
            text-align:center;
            background:rgba(255,255,255,0.92);
            border-radius:12px;
            font-weight:bold;
            color:#2e7d32;
        }
    </style>

    <div id="newOrderOverlay">
        <div class="box">
            <div class="title">🔥 新單來了</div>
            <div id="newOrderCountText" class="count">目前有 0 張未處理新單</div>
            <div class="hint">請按下訂單的「🔵 開始製作」才會停止提醒</div>
        </div>
    </div>

    <div style="display:flex;justify-content:space-around;padding:14px;background:rgba(255,255,255,0.94);position:sticky;top:0;box-shadow:0 2px 10px rgba(0,0,0,0.15);z-index:999;">
        <a href="/staff" style="flex:1;margin:0 5px;padding:14px;background:#4caf50;color:white;border-radius:12px;text-align:center;text-decoration:none;font-weight:bold;">🧑‍🍳 店員點餐</a>
        <a href="/kitchen" style="flex:1;margin:0 5px;padding:14px;background:#ff9800;color:white;border-radius:12px;text-align:center;text-decoration:none;font-weight:bold;">🍳 廚房</a>
        <a href="/close" style="flex:1;margin:0 5px;padding:14px;background:#2196f3;color:white;border-radius:12px;text-align:center;text-decoration:none;font-weight:bold;">💰 營收</a>
    </div>

    <div id="soundBox" style="max-width:800px;margin:10px auto;padding:10px;text-align:center;">
        <button id="enableSoundBtn" style="width:90%;max-width:500px;padding:16px;font-size:20px;background:#e53935;color:white;border:none;border-radius:12px;font-weight:bold;">
            🔊 點我啟用新單音效
        </button>
        <div id="soundStatus" style="display:none;margin-top:8px;color:green;font-weight:bold;">
            ✅ 音效已啟用，新單會直接響
        </div>
    </div>

    <div id="wakeLockStatus">
        📱 平板防休眠：尚未啟用（按上方音效按鈕後會一起啟用）
    </div>

    <div id="kitchenContent">
    """

    html += kitchen_content_html()

    html += """
    </div>

    <script src="https://cdn.socket.io/4.7.5/socket.io.min.js"></script>
    <script>
    const socket = io();
    let soundReady = false;
    let wakeLock = null;

    const sound = new Audio('/static/notify.mp3');
    sound.preload = 'auto';
    sound.loop = true;

    const btn = document.getElementById('enableSoundBtn');
    const statusText = document.getElementById('soundStatus');
    const overlay = document.getElementById('newOrderOverlay');
    const countText = document.getElementById('newOrderCountText');
    const wakeLockStatus = document.getElementById('wakeLockStatus');

    async function requestWakeLock() {
        try {
            if ('wakeLock' in navigator) {
                wakeLock = await navigator.wakeLock.request('screen');
                wakeLockStatus.innerHTML = '📱 平板防休眠：已啟用';
                wakeLockStatus.style.color = '#2e7d32';

                wakeLock.addEventListener('release', () => {
                    wakeLockStatus.innerHTML = '📱 平板防休眠：已暫停，請保持此頁開啟';
                    wakeLockStatus.style.color = '#e53935';
                });
            } else {
                wakeLockStatus.innerHTML = '📱 此瀏覽器不支援防休眠，請到平板設定把螢幕自動鎖定關閉';
                wakeLockStatus.style.color = '#e53935';
            }
        } catch (err) {
            wakeLockStatus.innerHTML = '📱 防休眠啟用失敗，請再點一次音效按鈕或調整平板設定';
            wakeLockStatus.style.color = '#e53935';
        }
    }

    document.addEventListener('visibilitychange', async () => {
        if (document.visibilityState === 'visible' && soundReady) {
            await requestWakeLock();
            checkNewOrders();
        }
    });

    function updateAlert(count) {
        if (count > 0) {
            overlay.style.display = 'flex';
            document.body.classList.add('has-new-order');
            countText.innerHTML = '目前有 ' + count + ' 張未處理新單';

            if (soundReady && sound.paused) {
                sound.currentTime = 0;
                sound.play().catch(() => {});
            }
        } else {
            overlay.style.display = 'none';
            document.body.classList.remove('has-new-order');
            sound.pause();
            sound.currentTime = 0;
        }
    }

    function checkNewOrders() {
        fetch('/api/new_order_count')
            .then(response => response.json())
            .then(data => {
                updateAlert(data.count || 0);
            })
            .catch(() => {});
    }

    function refreshKitchen() {
        fetch('/kitchen/content')
            .then(response => response.text())
            .then(html => {
                document.getElementById('kitchenContent').innerHTML = html;
                checkNewOrders();
            })
            .catch(() => {});
    }

    if (btn) {
        btn.addEventListener('click', async function() {
            sound.play().then(async () => {
                sound.pause();
                sound.currentTime = 0;
                soundReady = true;
                btn.style.display = 'none';
                statusText.style.display = 'block';
                await requestWakeLock();
                checkNewOrders();
            }).catch(() => {
                alert('手機瀏覽器擋住音效，請再點一次啟用');
            });
        });
    }

    function markMaking(orderId) {
        fetch('/prepare/' + orderId + '?ajax=1')
            .then(() => {
                refreshKitchen();
            })
            .catch(() => location.reload());
    }

    function markDone(orderId) {
        fetch('/done/' + orderId + '?ajax=1')
            .then(() => refreshKitchen())
            .catch(() => location.reload());
    }

    function deleteOrder(orderId) {
        if (!confirm('確定要刪除這張訂單嗎？刪除後不會算進營收，且無法復原。')) {
            return;
        }

        fetch('/kitchen/delete/' + orderId + '?ajax=1')
            .then(() => refreshKitchen())
            .catch(() => location.reload());
    }

    socket.on('new_order', function() {
        refreshKitchen();
    });

    socket.on('kitchen_update', function() {
        refreshKitchen();
    });

    // 每 10 秒自動確認一次，避免網路或 socket 暫時斷線時漏掉新單
    setInterval(checkNewOrders, 10000);

    // 進入廚房頁時先檢查一次
    checkNewOrders();
    </script>
    """

    return html


@app.route("/prepare/<int:order_id>")
def prepare(order_id):
    conn = db_connect()
    c = conn.cursor()
    c.execute("SELECT * FROM orders WHERE id=?", (order_id,))
    row = c.fetchone()
    if row and is_future_order(row):
        conn.close()
        if request.args.get("ajax") == "1":
            return "FUTURE_ORDER"
        return closed_page("預訂單尚不能製作", future_order_block_message(row), "/kitchen")

    c.execute("UPDATE orders SET status='製作中' WHERE id=?", (order_id,))
    conn.commit()
    conn.close()

    socketio.emit("kitchen_update", {"msg": "updated"})

    if request.args.get("ajax") == "1":
        return "OK"

    return "<script>window.location='/kitchen'</script>"



@app.route("/close")
def close():
    conn = db_connect()
    c = conn.cursor()

    # 這裡統計目前資料庫內的營業資料
    # 因為你每天收店會按「清除營業資料」，所以這裡等於今日營收
    c.execute("SELECT SUM(total), COUNT(*) FROM orders")
    data = c.fetchone()

    c.execute("SELECT items FROM orders")
    item_rows = c.fetchall()

    c.execute("""
    SELECT
        SUM(CASE WHEN status='新單' OR status IS NULL THEN 1 ELSE 0 END),
        SUM(CASE WHEN status='製作中' THEN 1 ELSE 0 END),
        SUM(CASE WHEN status='已完成' THEN 1 ELSE 0 END)
    FROM orders
    """)
    status_row = c.fetchone()

    conn.close()

    total = data[0] or 0
    count = data[1] or 0
    avg = round(total / count) if count else 0

    new_count = status_row[0] or 0
    making_count = status_row[1] or 0
    done_count = status_row[2] or 0

    sales = parse_sales_from_items(item_rows)
    accepting = is_accepting_orders()
    soldout_items = get_soldout_items()

    egg_count = 0
    noodle_count = 0
    sauce_count = {}
    done_level_count = {}

    for (items_text,) in item_rows:
        if not items_text:
            continue

        for line in items_text.splitlines():
            if line.startswith("🕒") or line.startswith("📞"):
                continue

            qty = 1
            match = re.search(r"x(\d+)\s*$", line)
            if match:
                qty = int(match.group(1))

            if "+蛋" in line:
                egg_count += qty

            if "+麵" in line:
                noodle_count += qty

            sauce_match = re.search(r"醬:([^(\s|]+)", line)
            if sauce_match:
                sauce = sauce_match.group(1)
                sauce_count[sauce] = sauce_count.get(sauce, 0) + qty

            done_match = re.search(r"熟度:([^|\s]+)", line)
            if done_match:
                done_level = done_match.group(1)
                done_level_count[done_level] = done_level_count.get(done_level, 0) + qty

    def rank_html(title, data_dict, unit="份"):
        if not data_dict:
            return f"""
            <div style="background:white;padding:15px;border-radius:14px;margin-top:12px;">
                <h2 style="margin-top:0;">{title}</h2>
                <p style="color:#666;text-align:center;">目前沒有資料</p>
            </div>
            """

        rows_html = ""
        rank = 1

        for name, qty in sorted(data_dict.items(), key=lambda x: x[1], reverse=True):
            medal = "🥇" if rank == 1 else "🥈" if rank == 2 else "🥉" if rank == 3 else "•"

            rows_html += f"""
            <div style="
                display:flex;
                justify-content:space-between;
                align-items:center;
                background:#f8f8f8;
                margin:8px 0;
                padding:14px;
                border-radius:12px;
                font-size:18px;
            ">
                <span>{medal} {name}</span>
                <b>{qty} {unit}</b>
            </div>
            """

            rank += 1

        return f"""
        <div style="background:white;padding:15px;border-radius:14px;margin-top:12px;">
            <h2 style="margin-top:0;">{title}</h2>
            {rows_html}
        </div>
        """

    sales_html = rank_html("🔥 今日熱銷排行", sales)
    sauce_html = rank_html("🍄 醬料統計", sauce_count, "次")
    done_html = rank_html("🥩 熟度統計", done_level_count, "份")

    accept_btn_text = "🔴 暫停接單" if accepting else "🟢 開始接單"
    accept_btn_color = "#e53935" if accepting else "#4caf50"
    accept_status_text = "🟢 目前接單中" if accepting else "🔴 目前暫停接單"

    soldout_html = ""
    for name in menu.keys():
        soldout = name in soldout_items
        btn_text = "恢復販售" if soldout else "設為售完"
        btn_color = "#4caf50" if soldout else "#e53935"
        status_text = "售完" if soldout else "販售中"
        status_color = "#e53935" if soldout else "green"

        soldout_html += f"""
        <div style="display:flex;align-items:center;justify-content:space-between;background:#f8f8f8;margin:8px 0;padding:12px;border-radius:12px;gap:10px;">
            <div>
                <b style="font-size:18px;">{name}</b><br>
                <span style="color:{status_color};font-weight:bold;">{status_text}</span>
            </div>
            <a href="/toggle_soldout/{name}" style="padding:10px 12px;background:{btn_color};color:white;border-radius:10px;text-decoration:none;font-weight:bold;white-space:nowrap;">
                {btn_text}
            </a>
        </div>
        """

    control_html = f"""
    <div class="card">
        <h2 style="margin-top:0;">⚙️ 接單控制</h2>

        <div style="background:#f8f8f8;padding:15px;border-radius:14px;text-align:center;margin-bottom:12px;">
            <div style="font-size:20px;font-weight:bold;margin-bottom:10px;">{accept_status_text}</div>
            <a href="/toggle_accepting" style="display:block;padding:16px;background:{accept_btn_color};color:white;border-radius:12px;text-decoration:none;font-size:20px;font-weight:bold;">
                {accept_btn_text}
            </a>
        </div>

        <h2>📦 商品售完控制</h2>
        {soldout_html}
    </div>
    """

    return f"""
    <style>
        body {{
            margin:0;
            font-family:Arial;
            background-image:url('/static/bg.png');
            background-size:cover;
            background-position:center;
            background-attachment:fixed;
        }}

        .wrap {{
            max-width:620px;
            margin:auto;
            padding:20px;
        }}

        .card {{
            background:rgba(255,255,255,0.94);
            padding:20px;
            border-radius:18px;
            box-shadow:0 4px 15px rgba(0,0,0,0.15);
            margin-bottom:15px;
        }}

        .main-money {{
            background:linear-gradient(135deg,#4caf50,#2e7d32);
            color:white;
            text-align:center;
            padding:28px 20px;
            border-radius:18px;
            box-shadow:0 4px 15px rgba(0,0,0,0.2);
        }}

        .money {{
            font-size:46px;
            font-weight:bold;
            margin:10px 0;
        }}

        .grid {{
            display:grid;
            grid-template-columns:1fr 1fr;
            gap:10px;
            margin-top:15px;
        }}

        .stat {{
            background:white;
            padding:16px;
            border-radius:14px;
            text-align:center;
            box-shadow:0 2px 8px rgba(0,0,0,0.08);
        }}

        .stat-title {{
            color:#666;
            font-size:16px;
        }}

        .stat-num {{
            font-size:28px;
            font-weight:bold;
            margin-top:6px;
        }}

        .btn {{
            display:block;
            text-align:center;
            margin-top:12px;
            padding:16px;
            border-radius:14px;
            text-decoration:none;
            font-size:18px;
            font-weight:bold;
            color:white;
        }}
    </style>

    <div class="wrap">

        <div class="card" style="text-align:center;">
            <h1 style="margin:0;">🏁 營業結算</h1>
            <p style="color:#666;margin-bottom:0;">目前資料庫內的營業統計</p>
        </div>

        <div class="main-money">
            <div style="font-size:20px;">💰 總營業額</div>
            <div class="money">{total} 元</div>
            <div style="font-size:18px;">訂單數：{count} ｜ 平均客單：{avg} 元</div>
        </div>

        <div class="grid">
            <div class="stat">
                <div class="stat-title">🟠 新單</div>
                <div class="stat-num" style="color:#ff9800;">{new_count}</div>
            </div>

            <div class="stat">
                <div class="stat-title">🔵 製作中</div>
                <div class="stat-num" style="color:#2196f3;">{making_count}</div>
            </div>

            <div class="stat">
                <div class="stat-title">✅ 已完成</div>
                <div class="stat-num" style="color:green;">{done_count}</div>
            </div>

            <div class="stat">
                <div class="stat-title">平均客單</div>
                <div class="stat-num" style="color:#2e7d32;">{avg}</div>
            </div>
        </div>

        <div class="grid">
            <div class="stat">
                <div class="stat-title">🥚 加蛋</div>
                <div class="stat-num">{egg_count}</div>
            </div>

            <div class="stat">
                <div class="stat-title">🍜 加麵</div>
                <div class="stat-num">{noodle_count}</div>
            </div>
        </div>

        {sales_html}

        {sauce_html}

        {done_html}

        {control_html}

        <form action="/reset" method="post" onsubmit="return confirm('確定要清除所有訂單嗎？這個動作無法復原')">
            <button style="
                width:100%;
                margin-top:20px;
                padding:18px;
                font-size:20px;
                background:#e53935;
                color:white;
                border:none;
                border-radius:14px;
                box-shadow:0 2px 8px rgba(0,0,0,0.2);
                font-weight:bold;
            ">
                🧹 清除所有營業資料
            </button>
        </form>

        <a href="/kitchen" class="btn" style="background:#ff9800;">🍳 回廚房</a>
        <a href="/" class="btn" style="background:#2196f3;">🍔 回首頁</a>

    </div>
    """


@app.route("/toggle_accepting")
def toggle_accepting():
    current = is_accepting_orders()
    set_accepting_orders(not current)

    socketio.emit("kitchen_update", {"msg": "settings_updated"})
    return "<script>window.location='/close'</script>"


@app.route("/toggle_soldout/<name>")
def toggle_soldout(name):
    if name not in menu:
        return "沒有這個品項"

    soldout_items = get_soldout_items()

    if name in soldout_items:
        soldout_items.remove(name)
    else:
        soldout_items.add(name)

    set_soldout_items(soldout_items)

    socketio.emit("kitchen_update", {"msg": "settings_updated"})
    return "<script>window.location='/close'</script>"


@app.route("/done/<int:order_id>")
def done(order_id):
    conn = db_connect()
    c = conn.cursor()
    c.execute("SELECT * FROM orders WHERE id=?", (order_id,))
    row = c.fetchone()
    if row and is_future_order(row):
        conn.close()
        if request.args.get("ajax") == "1":
            return "FUTURE_ORDER"
        return closed_page("預訂單尚不能完成", future_order_block_message(row), "/kitchen")

    c.execute("UPDATE orders SET status='已完成' WHERE id=?", (order_id,))
    conn.commit()
    conn.close()

    socketio.emit("kitchen_update", {"msg": "updated"})

    if request.args.get("ajax") == "1":
        return "OK"

    return "<script>window.location='/kitchen'</script>"


@app.route("/reset", methods=["POST"])
def reset():
    conn = db_connect()
    c = conn.cursor()
    c.execute("DELETE FROM orders")
    conn.commit()
    conn.close()
    return """
    <style>
        body {margin:0;font-family:Arial;background-image:url('/static/bg.png');background-size:cover;background-position:center;background-attachment:fixed;}
    </style>
    <div style="max-width:500px;margin:80px auto;background:rgba(255,255,255,0.92);padding:30px;border-radius:18px;text-align:center;box-shadow:0 4px 15px rgba(0,0,0,0.18);">
        <h1>已清除所有營業資料</h1>
        <a href="/" style="display:block;padding:18px;margin-top:12px;border-radius:14px;text-decoration:none;font-size:20px;font-weight:bold;color:white;background:#2196f3;">回首頁</a>
    </div>
    """


if __name__ == "__main__":
    socketio.run(app, host="0.0.0.0", port=5001, allow_unsafe_werkzeug=True)
