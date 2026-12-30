import json
import os
import random
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

MAP_URL = "https://foodflight-aichi.github.io/map/"

# URL入りの投稿は料金が高い(1件約0.2ドル)ため、1日2回だけにする。
# GitHub Actionsは数十分遅れることがあるので、時刻ではなく「時間帯」で判定する。
#   朝: 07:30の実行 → 7:00〜8:59 / 夜: 19:00の実行 → 19:00〜20:29
# (9:00の実行は9:00以降、20:30の実行は20:30以降に始まるので、混ざらない)
URL_WINDOWS_JST = [(7 * 60, 9 * 60), (19 * 60, 20 * 60 + 30)]

# Xの文字数の上限(日本語は1文字を2として数える。URLは何文字でも23)
MAX_LEN = 280

DATA_FILES = {
    "kodomo_shokudo": "data/spots.json",
    "food_bank": "data/foodbanks.json",
    "food_drive": "data/fooddrives.json",
    "takidashi": "data/soupkitchens.json",
}

CATEGORY_LABEL = {
    "kodomo_shokudo": "こども食堂",
    "food_bank": "フードバンク",
    "food_drive": "フードドライブBOX",
    "takidashi": "炊き出し",
}

CATEGORY_SHORT = {
    "kodomo_shokudo": "こども食堂",
    "food_bank": "フードバンク",
    "takidashi": "炊き出し",
    "food_drive": "フードドライブ",
}

LOG_PATH = Path("data/posted_log.json")
TOPICS_PATH = Path("data/topics.json")

URL_LIKE = re.compile(
    r"https?://\S+|www\.\S+|\b[\w-]+(?:\.[\w-]+)*\.(?:com|jp|net|org|io|info|co)\b\S*",
    re.IGNORECASE,
)

# 住所から市町村を取り出す(「知多郡阿久比町」→阿久比町、「蒲郡市」→蒲郡市)
TOWN_IN_GUN = re.compile(r"^(?:愛知県)?[^\s市区町村]+郡([^\s市区町村郡]+[町村])")
CITY = re.compile(r"^(?:愛知県)?([^\s市区町村]+市)")


def xlen(text):
    """Xが数える長さ。日本語・絵文字は2、URLは23。"""
    urls = text.count(MAP_URL)
    body = text.replace(MAP_URL, "")
    total = 0
    for ch in body:
        o = ord(ch)
        if o <= 0x10FF or 0x2000 <= o <= 0x200D or 0x2010 <= o <= 0x201F or 0x2032 <= o <= 0x2037:
            total += 1
        else:
            total += 2
    return total + 23 * urls


def current_minutes_jst():
    """JSTの現在時刻を「0時からの分」で返す。テスト用に JST_TIME_OVERRIDE=HH:MM で上書きできる。"""
    override = os.environ.get("JST_TIME_OVERRIDE")
    if override:
        h, m = override.split(":")
        return int(h) * 60 + int(m)
    now = datetime.now(timezone(timedelta(hours=9)))
    return now.hour * 60 + now.minute


def current_month_jst():
    """JSTの現在の月。テスト用に MONTH_OVERRIDE=数字 で上書きできる。"""
    override = os.environ.get("MONTH_OVERRIDE")
    if override:
        return int(override)
    return datetime.now(timezone(timedelta(hours=9))).month


def is_url_slot(minutes):
    return any(start <= minutes < end for start, end in URL_WINDOWS_JST)


def city_of(spot):
    if spot.get("city"):
        return spot["city"]
    address = spot.get("address", "").strip()
    m = TOWN_IN_GUN.match(address) or CITY.match(address)
    return m.group(1) if m else ""


def load_all_spots():
    all_spots = []
    for category, path in DATA_FILES.items():
        p = Path(path)
        if not p.exists():
            continue
        with p.open(encoding="utf-8") as f:
            items = json.load(f)
        for item in items:
            item = dict(item)
            item["_category"] = category
            item["_key"] = f"{category}:{item.get('id')}"
            all_spots.append(item)
    return all_spots


def load_topics():
    if not TOPICS_PATH.exists():
        return []
    with TOPICS_PATH.open(encoding="utf-8") as f:
        return json.load(f)


def load_posted_log():
    if not LOG_PATH.exists():
        return []
    with LOG_PATH.open(encoding="utf-8") as f:
        return json.load(f)


def save_posted_log(log):
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("w", encoding="utf-8") as f:
        json.dump(log, f, ensure_ascii=False, indent=2)


def pick_unposted_spot(all_spots, posted_keys):
    candidates = [s for s in all_spots if s["_key"] not in posted_keys]
    if not candidates:
        candidates = all_spots
    return random.choice(candidates) if candidates else None


def pick_topic(topics, posted_log, month, need_cta):
    """まだ投稿していない話題を優先して選ぶ。全部出し終えたら、いちばん前に出した話題から順に使う。"""
    eligible = [
        t for t in topics
        if (not t.get("months") or month in t["months"]) and (t.get("cta") or not need_cta)
    ]
    if not eligible:
        return None
    last_index = {}
    for i, key in enumerate(posted_log):
        last_index[key] = i
    unposted = [t for t in eligible if f"topic:{t['id']}" not in last_index]
    if unposted:
        return random.choice(unposted)
    return min(eligible, key=lambda t: last_index[f"topic:{t['id']}"])


def link_lines(with_url, lead):
    """URL入りの時は地図のURL、URLなしの時はプロフィール誘導の1行を返す。"""
    if with_url:
        return [lead, MAP_URL]
    return ["▶地図はプロフィールのリンクから"]


def strip_urls(text):
    """URLなし投稿にURLらしき文字列が混ざっていたら取り除く(高い料金区分になるため)。"""
    cleaned = URL_LIKE.sub("", text)
    return re.sub(r"[ \t]+\n", "\n", cleaned).strip()


def build_spot_pickup_text(spot, with_url):
    label = CATEGORY_LABEL.get(spot["_category"], "拠点")
    name = spot.get("name", "")
    address = spot.get("address", spot.get("city", ""))
    schedule = spot.get("schedule", "")
    conditions = spot.get("conditions", "")

    lines = ["【拠点ピックアップ】", f"{address}の「{name}」さんをご紹介📍"]
    if schedule:
        lines.append(f"開催:{schedule}")
    if conditions:
        lines.append(conditions)
    lines.append("")
    lines.extend(link_lines(with_url, "▶詳細は地図で"))
    lines.append("")
    lines.append(f"#{label} #愛知")
    return "\n".join(lines)


def build_topic_text(topic, with_url):
    """話題の文章を作る。地図への案内(CTA)は、ハッシュタグの前に入れる。長すぎる時は案内→タグの順に省く。"""
    text = topic["text"].strip()
    body, tags = text, ""
    idx = text.rfind("\n\n#")
    if idx != -1 and all(w.startswith("#") for w in text[idx + 2:].split()):
        body, tags = text[:idx], text[idx + 2:]

    def assemble(cta, with_tags):
        parts = [body]
        if cta:
            parts.append("\n".join(link_lines(with_url, "▶地図はこちら")))
        if with_tags and tags:
            parts.append(tags)
        return "\n\n".join(parts)

    wants_cta = bool(topic.get("cta"))
    for cta, with_tags in ((wants_cta, True), (False, True), (False, False)):
        candidate = assemble(cta, with_tags)
        if xlen(candidate) <= MAX_LEN:
            return candidate
    return assemble(False, False)


def build_city_info_text(all_spots, with_url):
    """地図に載っている件数を、市町村ごとに紹介する(データから自動で作る)。"""
    counts = {}
    for s in all_spots:
        city = city_of(s)
        if not city:
            continue
        counts.setdefault(city, {}).setdefault(s["_category"], 0)
        counts[city][s["_category"]] += 1
    cities = [c for c, v in counts.items() if sum(v.values()) >= 3]
    if not cities:
        return None
    city = random.choice(cities)
    lines = [f"【{city}の食支援マップ】", "地域たすけあいマップに載せているのは"]
    for cat in ("kodomo_shokudo", "food_bank", "takidashi", "food_drive"):
        n = counts[city].get(cat, 0)
        if n:
            lines.append(f"・{CATEGORY_SHORT[cat]} {n}か所")
    lines.append("")
    lines.extend(link_lines(with_url, "▶地図はこちら"))
    lines.append("")
    lines.append(f"#{city} #愛知")
    return "\n".join(lines)


def build_stats_text(all_spots, with_url):
    total = len(all_spots)
    lines = [
        f"【愛知県内{total}拠点を地図に掲載📍】",
        "こども食堂・フードバンク・炊き出し・フードドライブBOXを1つのマップで検索できます。",
        "利用は無料、誰でも使えます。",
        "",
    ]
    lines.extend(link_lines(with_url, "▶地図はこちら"))
    lines.append("")
    lines.append("#こども食堂 #フードバンク #愛知 #地域たすけあいマップ")
    return "\n".join(lines)


def build_recruit_text():
    lines = [
        "【掲載団体さま募集中】",
        "こども食堂・フードバンク・炊き出し・フードドライブを運営されている方、地図への掲載は無料です📍",
        "",
        "情報を届けたい方に、ちゃんと届く場所を作っています。",
        "掲載希望・情報提供はDMまたはリプライでお気軽にどうぞ。",
        "",
        "#こども食堂 #フードバンク募集 #愛知",
    ]
    return "\n".join(lines)


# ジャンルの出やすさ(数が多いほど出やすい)
GENRE_WEIGHTS = {
    "spot_pickup": 4,  # 拠点の紹介
    "topic": 4,        # こども食堂・フードバンクなどの豆知識・季節の話題
    "city_info": 1,    # 市町村ごとの件数
    "stats": 1,        # 掲載数
    "recruit": 1,      # 団体募集(URLなし)
}


def choose_genre(with_url):
    genres = []
    for genre, weight in GENRE_WEIGHTS.items():
        if with_url and genre == "recruit":
            # URL入りの枠(高い)は、URLを使わない「団体募集」で無駄にしない
            continue
        genres.extend([genre] * weight)
    return random.choice(genres)


def build_post(genre, all_spots, topics, posted_log, month, with_url):
    """(本文, 投稿済みに記録するキー or None) を返す。作れない時は (None, None)。"""
    posted_keys = set(posted_log)
    if genre == "spot_pickup" and all_spots:
        spot = pick_unposted_spot(all_spots, posted_keys)
        return build_spot_pickup_text(spot, with_url), spot["_key"]
    if genre == "topic":
        topic = pick_topic(topics, posted_log, month, need_cta=with_url)
        if topic:
            return build_topic_text(topic, with_url), f"topic:{topic['id']}"
        return None, None
    if genre == "city_info":
        return build_city_info_text(all_spots, with_url), None
    if genre == "stats":
        return build_stats_text(all_spots, with_url), None
    if genre == "recruit":
        return build_recruit_text(), None
    return None, None


def make_post(all_spots, topics, posted_log, month, with_url, genre=None):
    """文字数に収まる投稿ができるまで、数回やり直す。"""
    for _ in range(10):
        g = genre or choose_genre(with_url)
        text, log_key = build_post(g, all_spots, topics, posted_log, month, with_url)
        if not text:
            continue
        if not with_url:
            text = strip_urls(text)
        if xlen(text) <= MAX_LEN:
            return g, text, log_key
    # 最後の手段: 短い団体募集(URLなし)
    return "recruit", build_recruit_text(), None


def main():
    all_spots = load_all_spots()
    topics = load_topics()
    posted_log = load_posted_log()

    minutes = current_minutes_jst()
    month = current_month_jst()
    with_url = is_url_slot(minutes)

    genre, text, log_key = make_post(all_spots, topics, posted_log, month, with_url)

    print(
        f"JST {minutes // 60:02d}:{minutes % 60:02d} / URL入り: {with_url} / "
        f"ジャンル: {genre} / 長さ: {xlen(text)}"
    )

    if os.environ.get("DRY_RUN") == "1":
        print("--- DRY RUN(投稿しません) ---")
        print(text)
        return

    import tweepy

    client = tweepy.Client(
        consumer_key=os.environ["X_API_KEY"],
        consumer_secret=os.environ["X_API_KEY_SECRET"],
        access_token=os.environ["X_ACCESS_TOKEN"],
        access_token_secret=os.environ["X_ACCESS_TOKEN_SECRET"],
    )

    try:
        response = client.create_tweet(text=text)
    except tweepy.Forbidden as e:
        # 「同じ文面の連投(重複)」で拒否された時だけ、別の拠点ピックアップに切り替えて1回だけ再試行する。
        # 支出上限・権限などが原因の403は、再試行しても直らないので、そのままエラーにする。
        if "duplicate" not in str(e).lower():
            print("投稿が拒否されました(重複ではありません。支出上限や権限を確認してください):", e)
            raise
        print("同じ文面の重複で拒否されました。拠点ピックアップに切り替えて再試行します:", e)
        genre, text, log_key = make_post(
            all_spots, topics, posted_log, month, with_url, genre="spot_pickup"
        )
        response = client.create_tweet(text=text)

    print("投稿しました:")
    print(text)
    print("response:", response.data)

    if log_key:
        posted_log.append(log_key)
    save_posted_log(posted_log)


if __name__ == "__main__":
    main()
