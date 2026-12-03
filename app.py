from __future__ import annotations
import streamlit as st
from typing import Optional
import pandas as pd
import numpy as np
import datetime
import os
import json
import sqlite3
import re
import math
import html

# Google Generative AI (Gemini)
try:
    import google.generativeai as genai
    HAS_GENAI = True
except ImportError:
    HAS_GENAI = False

# gspread & Google Auth
import gspread
from google.oauth2.service_account import Credentials

# ==========================================
# ページ基本設定 & レスポンシブ / 印刷 CSS
# ==========================================
st.set_page_config(
    page_title="AI学習パートナー - 松江北高理数科・医学部特化",
    page_icon="🎓",
    layout="wide",
    initial_sidebar_state="auto"
)

st.markdown("""
<style>
    /* スマホ画面の余白・タップ領域最適化 */
    @media (max-width: 768px) {
        .block-container {
            padding-top: 1.0rem !important;
            padding-bottom: 2rem !important;
            padding-left: 0.75rem !important;
            padding-right: 0.75rem !important;
        }
        .stTabs [data-baseweb="tab-list"] {
            gap: 4px;
            overflow-x: auto;
            white-space: nowrap;
            -webkit-overflow-scrolling: touch;
        }
        .stTabs [data-baseweb="tab"] {
            font-size: 0.85rem !important;
            padding: 8px 10px !important;
        }
        .stButton>button {
            width: 100%;
            border-radius: 8px;
            padding: 10px 14px;
            font-size: 0.95rem;
        }
        [data-testid="stMetricValue"] {
            font-size: 1.35rem !important;
        }
    }

    /* ブラウザ印刷 (Cmd+P) 用：テスト用紙のみをA4で綺麗に印刷 */
    @media print {
        [data-testid="stSidebar"],
        [data-testid="stHeader"],
        [data-testid="stToolbar"],
        .no-print {
            display: none !important;
        }
        .block-container {
            padding: 0 !important;
            max-width: 100% !important;
        }
        .print-card {
            page-break-inside: avoid;
        }
    }
</style>
""", unsafe_allow_html=True)

# ==========================================
# 定数・設定
# ==========================================
DB_PATH = os.path.join(os.path.dirname(__file__), "ai_study_partner.db")
DEFAULT_SPREADSHEET_ID = "1ZFTjAOHDhlk8S3e35gEwxy-LXfupl7x_86s4lqKWFEw"
DEFAULT_NOTEBOOKLM_URL = "https://notebooklm.google.com/"
SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive"
]

ALL_SYNC_TABLES = [
    "study_logs",
    "weakness_db",
    "target_roadmap",
    "chat_history",
    "app_meta",
    "exam_records",
    "unit_progress",
]

DEFAULT_WELCOME_CHAT = (
    "こんにちは！質問部屋へようこそ。\n\n"
    "数学・化学・物理・英語で「途中から止まった」「なんでこう変形するの？」と思ったら、"
    "言葉でも**問題の写真**でもそのまま送ってください。\n\n"
    "上のスイッチで **『💡 ヒントで考える』** と **『📖 サクッと解説を見る』** をいつでも切り替えられます。"
)


def extract_spreadsheet_id(input_str: str) -> str:
    """GoogleスプレッドシートのURLまたはID文字列からシートIDを抽出する。"""
    input_str = (input_str or "").strip()
    match = re.search(r"/d/([a-zA-Z0-9-_]+)", input_str)
    return match.group(1) if match else input_str


def render_badge(label: str, icon: str = ""):
    """Streamlit バージョン差異に配慮してバッジを表示する。"""
    if hasattr(st, "badge"):
        st.badge(label, icon=icon or None)
    else:
        prefix = f"{icon} " if icon else ""
        st.caption(f"**[{prefix}{label}]**")


# ==========================================
# ローカルSQLiteデータベース & Googleスプレッドシート双方向同期
# ==========================================

def get_db_connection():
    """SQLite データベース接続を取得する。"""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_local_db():
    """SQLite テーブルを作成し、未登録時のみスケジュールと単元リストを初期化する。"""
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS study_logs (
            log_id TEXT PRIMARY KEY,
            date TEXT,
            subject TEXT,
            task_name TEXT,
            target_hours REAL,
            actual_hours REAL,
            completed INTEGER,
            exp_earned INTEGER
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS weakness_db (
            id TEXT PRIMARY KEY,
            subject TEXT,
            unit TEXT,
            topic TEXT,
            miss_reason TEXT,
            hint TEXT,
            interval_days INTEGER,
            last_reviewed TEXT,
            retention_rate INTEGER,
            status TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS target_roadmap (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category TEXT,
            title TEXT,
            target_date TEXT,
            progress_or_score TEXT,
            memo TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS chat_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            role TEXT,
            content TEXT,
            created_at TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS app_meta (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS exam_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            exam_name TEXT,
            date TEXT,
            math_dev REAL,
            eng_dev REAL,
            sci_dev REAL,
            total_dev REAL,
            school_rank TEXT,
            memo TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS unit_progress (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subject TEXT,
            unit_name TEXT,
            status TEXT,
            focus_gold_ok INTEGER,
            updated_at TEXT
        )
    """)
    conn.commit()

    today_str = datetime.date.today().strftime("%Y-%m-%d")

    # 予定ロードマップ（松江北高校 公式年間予定に準拠・偽の過去達成値は入れない）
    cur.execute("SELECT COUNT(*) FROM target_roadmap")
    if cur.fetchone()[0] == 0:
        seed_roadmap = [
            ("exam", "3学期 課題テスト（数・英）", "2027-01-08", "冬休み総仕上げ", "冬休み明け最初の実力確認"),
            ("exam", "1月 進研模試（高1総合）", "2027-01-13", "偏差値目標を設定", "全国での現在地を確認"),
            ("exam", "校内実力テスト＆駿台模試", "2027-01-29", "記述力・思考力勝負", "1/29実力テスト・1/30駿台模試"),
            ("exam", "学年末試験", "2027-02-18", "高1総まとめ", "2/18(木)〜2/24(水) 高1最後の定期考査"),
            ("exam", "国公立大医学部 前期日程", "2029-02-25", "現役合格ターゲット", "長期目標"),
            ("subject", "数学 (数I・A / 先取り数II・B)", "2027-03-31", "0", "Focus Gold・学校プリントの定着"),
            ("subject", "英語 (精読・単語・文法)", "2027-03-31", "0", "自分の使っている単語帳・問題集"),
            ("subject", "物理 (物理基礎・力学)", "2027-03-31", "0", "授業プリント・基礎問題精講など"),
            ("subject", "化学 (化学基礎・物質量・酸塩基)", "2027-03-31", "0", "モル計算・反応式・計算問題"),
            ("subject", "国語・情報 (古典・現代文・情報I)", "2027-03-31", "0", "定期テスト対策"),
        ]
        cur.executemany(
            "INSERT INTO target_roadmap (category, title, target_date, progress_or_score, memo) VALUES (?, ?, ?, ?, ?)",
            seed_roadmap
        )

    # チャット初期状態：正直なウェルカムメッセージ1通のみ（架空の生徒発言は入れない）
    cur.execute("SELECT COUNT(*) FROM chat_history")
    if cur.fetchone()[0] == 0:
        cur.execute(
            "INSERT INTO chat_history (role, content, created_at) VALUES (?, ?, ?)",
            ("assistant", DEFAULT_WELCOME_CHAT, datetime.datetime.now().isoformat())
        )

    # 単元リスト：最初はすべて「未着手 ⚪」から本人が自分でチェックする設計
    cur.execute("SELECT COUNT(*) FROM unit_progress")
    if cur.fetchone()[0] == 0:
        seed_units = [
            # 数学I・A
            ("数学I・A", "数と式・実数・集合と命題", "未着手 ⚪", 0, today_str),
            ("数学I・A", "2次関数（最大最小・場合分け）", "未着手 ⚪", 0, today_str),
            ("数学I・A", "2次方程式・2次不等式", "未着手 ⚪", 0, today_str),
            ("数学I・A", "図形と計量（三角比・正弦余弦定理）", "未着手 ⚪", 0, today_str),
            ("数学I・A", "場合の数と順列・組合せ", "未着手 ⚪", 0, today_str),
            ("数学I・A", "確率（条件付き確率・期待値）", "未着手 ⚪", 0, today_str),
            ("数学I・A", "図形の性質（チェバ・メネラウス・円）", "未着手 ⚪", 0, today_str),
            ("数学I・A", "データの分析・仮説検定", "未着手 ⚪", 0, today_str),
            # 数学II・B（先取り）
            ("数学II・B 先取り", "式と証明・複素数と方程式", "未着手 ⚪", 0, today_str),
            ("数学II・B 先取り", "図形と方程式（軌跡と領域）", "未着手 ⚪", 0, today_str),
            ("数学II・B 先取り", "三角関数（加法定理・合成）", "未着手 ⚪", 0, today_str),
            ("数学II・B 先取り", "指数関数・対数関数", "未着手 ⚪", 0, today_str),
            ("数学II・B 先取り", "微分法（接線・極大極小・最大最小）", "未着手 ⚪", 0, today_str),
            ("数学II・B 先取り", "積分法（定積分・面積計算）", "未着手 ⚪", 0, today_str),
            ("数学II・B 先取り", "数列（等差等比・漸化式・数学的帰納法）", "未着手 ⚪", 0, today_str),
            ("数学II・B 先取り", "ベクトル（平面・空間ベクトル）", "未着手 ⚪", 0, today_str),
            # 物理基礎
            ("物理基礎", "速度・等加速度直線運動", "未着手 ⚪", 0, today_str),
            ("物理基礎", "落体の運動（自由落下・投射）", "未着手 ⚪", 0, today_str),
            ("物理基礎", "力のつりあい・作用反作用", "未着手 ⚪", 0, today_str),
            ("物理基礎", "運動の法則（運動方程式 ma=F）", "未着手 ⚪", 0, today_str),
            ("物理基礎", "摩擦力・斜面上の物体の運動", "未着手 ⚪", 0, today_str),
            ("物理基礎", "圧力・浮力・気体の圧力", "未着手 ⚪", 0, today_str),
            ("物理基礎", "仕事と力学的エネルギー保存則", "未着手 ⚪", 0, today_str),
            # 化学基礎
            ("化学基礎", "物質の分類・原子の構造・周期表", "未着手 ⚪", 0, today_str),
            ("化学基礎", "化学結合（イオン・共有・金属）と結晶", "未着手 ⚪", 0, today_str),
            ("化学基礎", "物質量（mol）とアボガドロ定数", "未着手 ⚪", 0, today_str),
            ("化学基礎", "溶液の濃度（質量パーセント・モル濃度）", "未着手 ⚪", 0, today_str),
            ("化学基礎", "化学反応式と量的関係計算", "未着手 ⚪", 0, today_str),
            ("化学基礎", "酸・塩基の定義とpH・中和滴定", "未着手 ⚪", 0, today_str),
            ("化学基礎", "酸化還元反応と酸化数", "未着手 ⚪", 0, today_str),
        ]
        cur.executemany(
            "INSERT INTO unit_progress (subject, unit_name, status, focus_gold_ok, updated_at) VALUES (?, ?, ?, ?, ?)",
            seed_units
        )

    conn.commit()
    conn.close()


@st.cache_resource
def get_gspread_client():
    """サービスアカウント認証で gspread クライアントを返す（未設定時は None）。"""
    try:
        if hasattr(st, "secrets") and "gcp_service_account" in st.secrets:
            creds_info = dict(st.secrets["gcp_service_account"])
            creds = Credentials.from_service_account_info(creds_info, scopes=SCOPES)
            return gspread.authorize(creds)
    except Exception:
        pass

    candidate_paths = [
        os.path.join(os.path.dirname(__file__), "credentials.json"),
        os.path.join(os.path.dirname(__file__), "service_account.json"),
        os.path.join(os.path.dirname(__file__), ".streamlit", "credentials.json"),
        os.path.join(os.path.dirname(__file__), ".streamlit", "service_account.json"),
    ]
    for path in candidate_paths:
        if os.path.exists(path):
            try:
                creds = Credentials.from_service_account_file(path, scopes=SCOPES)
                return gspread.authorize(creds)
            except Exception:
                pass
    return None


def get_spreadsheet(sheet_id: str = None):
    """接続済みの Google スプレッドシートオブジェクトを返す。"""
    client = get_gspread_client()
    if client is None:
        return None
    target_id = sheet_id or st.session_state.get("spreadsheet_id", DEFAULT_SPREADSHEET_ID)
    if not target_id:
        return None
    try:
        return client.open_by_key(target_id)
    except Exception:
        return None


def sync_table_to_sheet(table_name: str):
    """指定した SQLite テーブルの内容を Google スプレッドシートの同名シートへ保存同期する。"""
    sh = get_spreadsheet()
    if sh is None or table_name not in ALL_SYNC_TABLES:
        return False
    try:
        conn = get_db_connection()
        df = pd.read_sql_query(f"SELECT * FROM {table_name}", conn)
        conn.close()

        try:
            ws = sh.worksheet(table_name)
        except gspread.WorksheetNotFound:
            ws = sh.add_worksheet(title=table_name, rows=max(len(df) + 20, 100), cols=max(len(df.columns) + 2, 12))

        if df.empty:
            headers = list(df.columns)
            ws.clear()
            if headers:
                ws.update([headers])
        else:
            clean_df = df.fillna("")
            values = [clean_df.columns.tolist()] + clean_df.astype(str).values.tolist()
            ws.clear()
            ws.update(values)
        return True
    except Exception:
        return False


def pull_sheets_to_sqlite(force: bool = False) -> tuple[bool, int]:
    """Google スプレッドシートに保存されているデータをローカル SQLite へ復元同期する。"""
    sh = get_spreadsheet()
    if sh is None:
        return False, 0

    synced_count = 0
    conn = get_db_connection()
    try:
        for table_name in ALL_SYNC_TABLES:
            try:
                ws = sh.worksheet(table_name)
                records = ws.get_all_records()
            except Exception:
                continue

            if not records:
                continue

            df_remote = pd.DataFrame(records)
            if df_remote.empty:
                continue

            cur = conn.cursor()
            cur.execute(f"DELETE FROM {table_name}")
            cols = [c for c in df_remote.columns if c]
            placeholders = ", ".join(["?"] * len(cols))
            col_list = ", ".join(cols)
            rows = [tuple(row[c] for c in cols) for _, row in df_remote.iterrows()]
            cur.executemany(f"INSERT INTO {table_name} ({col_list}) VALUES ({placeholders})", rows)
            synced_count += 1
        conn.commit()
    except Exception:
        conn.close()
        return False, synced_count
    conn.close()
    return synced_count > 0 or force, synced_count


init_local_db()

# Googleスプレッドシートが接続されている場合はセッション初回のみクラウドデータを復元
if not st.session_state.get("sheets_initialized", False):
    if get_spreadsheet() is not None:
        pull_sheets_to_sqlite()
    st.session_state["sheets_initialized"] = True


# ==========================================
# データ操作関数（SQLite + クラウド同期）
# ==========================================

def local_get_study_logs() -> pd.DataFrame:
    conn = get_db_connection()
    df = pd.read_sql_query("SELECT * FROM study_logs ORDER BY date ASC, log_id ASC", conn)
    conn.close()
    if not df.empty and "completed" in df.columns:
        df["completed"] = df["completed"].astype(int).astype(bool)
    return df


def local_update_task_completed(log_id: str, completed: bool):
    conn = get_db_connection()
    cur = conn.cursor()
    actual = 0.0
    cur.execute("SELECT target_hours FROM study_logs WHERE log_id = ?", (log_id,))
    row = cur.fetchone()
    if row and completed:
        actual = float(row["target_hours"] or 0.0)
    cur.execute(
        "UPDATE study_logs SET completed = ?, actual_hours = ? WHERE log_id = ?",
        (1 if completed else 0, actual, log_id)
    )
    conn.commit()
    conn.close()
    sync_table_to_sheet("study_logs")


def local_add_single_task(subject: str, task_name: str, hours: float, exp: int = 80):
    """今日のタスクを1件だけ素早く追加する。"""
    today_str = datetime.date.today().strftime("%Y-%m-%d")
    ts = datetime.datetime.now().strftime("%H%M%S%f")[:10]
    log_id = f"L-QUICK-{today_str}-{ts}"
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO study_logs VALUES (?, ?, ?, ?, ?, 0.0, 0, ?)",
        (log_id, today_str, subject, task_name, float(hours), int(exp))
    )
    conn.commit()
    conn.close()
    sync_table_to_sheet("study_logs")


def local_delete_task(log_id: str):
    """タスクを1件削除する。"""
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM study_logs WHERE log_id = ?", (log_id,))
    conn.commit()
    conn.close()
    sync_table_to_sheet("study_logs")


def local_set_today_plan_tasks(tasks: list[dict]):
    """今日の未完了プランを置き換え、日付入り一意IDで過去日の完了ログを上書きしない。"""
    today_str = datetime.date.today().strftime("%Y-%m-%d")
    ts = datetime.datetime.now().strftime("%H%M%S")
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM study_logs WHERE date = ? AND completed = 0", (today_str,))
    for i, t in enumerate(tasks):
        log_id = f"L-PLAN-{today_str}-{ts}-{i+1}"
        cur.execute(
            "INSERT INTO study_logs VALUES (?, ?, ?, ?, ?, 0.0, 0, ?)",
            (log_id, today_str, t["subject"], t["task_name"], float(t["hours"]), int(t["exp"]))
        )
    conn.commit()
    conn.close()
    sync_table_to_sheet("study_logs")


def local_get_meta(key: str, default: str = "") -> str:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT value FROM app_meta WHERE key = ?", (key,))
    row = cur.fetchone()
    conn.close()
    return str(row["value"]) if row else default


def local_set_meta(key: str, value: str, sync: bool = True):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("INSERT OR REPLACE INTO app_meta (key, value) VALUES (?, ?)", (key, str(value)))
    conn.commit()
    conn.close()
    if sync:
        sync_table_to_sheet("app_meta")


def local_get_streak_days() -> int:
    """連続学習日数を返す（初期値は0。前日または今日にチェックアウト済みなら継続）。"""
    val = local_get_meta("streak_days", "0")
    last_date = local_get_meta("last_checkout_date", "")
    try:
        streak = int(val)
    except ValueError:
        return 0
    if not last_date:
        return 0
    today = datetime.date.today()
    try:
        last_dt = datetime.datetime.strptime(last_date, "%Y-%m-%d").date()
        if (today - last_dt).days > 1:
            return 0
    except ValueError:
        pass
    return streak


def local_checkout_today(note: str, feedback: str) -> int:
    """夜のチェックアウトを記録し、連続日数を更新する。"""
    today = datetime.date.today()
    today_str = today.strftime("%Y-%m-%d")
    last_date = local_get_meta("last_checkout_date", "")
    current_streak = local_get_streak_days()

    if last_date != today_str:
        if last_date:
            try:
                last_dt = datetime.datetime.strptime(last_date, "%Y-%m-%d").date()
                current_streak = current_streak + 1 if (today - last_dt).days == 1 else 1
            except ValueError:
                current_streak = 1
        else:
            current_streak = 1
        local_set_meta("streak_days", str(current_streak), sync=False)
        local_set_meta("last_checkout_date", today_str, sync=False)

    local_set_meta("today_checkout_note", note, sync=False)
    local_set_meta("today_checkout_feedback", feedback, sync=True)
    return current_streak


def local_get_weakness_db() -> pd.DataFrame:
    conn = get_db_connection()
    df = pd.read_sql_query("SELECT * FROM weakness_db", conn)
    conn.close()
    return df


def compute_next_review_info(row: pd.Series) -> tuple[bool, int]:
    """(今日復習対象かどうか, 次回復習までの残日数) を返す。"""
    status = str(row.get("status", ""))
    if "完全定着マスター" in status:
        return False, 999
    if "要復習" in status:
        return True, 0
    interval_days = int(row.get("interval_days") or 1)
    last_reviewed = str(row.get("last_reviewed") or "")
    try:
        last_dt = datetime.datetime.strptime(last_reviewed, "%Y-%m-%d").date()
        next_dt = last_dt + datetime.timedelta(days=interval_days)
        days_until = (next_dt - datetime.date.today()).days
        return days_until <= 0, days_until
    except ValueError:
        return True, 0


def local_evaluate_weakness_review(weakness_id: str, rating: str) -> tuple[int, int, str]:
    """エビングハウス忘却曲線に基づき復習間隔・保持率・EXPを再計算してDB更新する。"""
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM weakness_db WHERE id = ?", (weakness_id,))
    row = cur.fetchone()
    if not row:
        conn.close()
        return 1, 50, "問題が見つかりません"

    current_interval = int(row["interval_days"] or 1)
    current_retention = int(row["retention_rate"] or 50)
    topic_name = row["topic"] or "復習問題"

    stages = [1, 3, 7, 14, 30]
    today_str = datetime.date.today().strftime("%Y-%m-%d")

    if rating == "perfect":
        if current_interval in stages:
            idx = stages.index(current_interval)
            next_interval = stages[min(idx + 1, len(stages) - 1)]
        else:
            next_interval = min(current_interval * 2, 30)
        next_retention = min(current_retention + 25, 95)
        status = "完全定着マスター 🎓" if current_interval >= 30 else "復習待ち"
        exp_gain = 120
        msg = (
            f"🎉 完全定着マスターに認定！（+{exp_gain} EXP）"
            if status == "完全定着マスター 🎓"
            else f"🎉 完璧！次回の復習は【{next_interval}日後】です（+{exp_gain} EXP）"
        )
    elif rating == "good":
        next_interval = current_interval
        next_retention = max(current_retention, 65)
        status = "復習待ち"
        exp_gain = 60
        msg = f"👍 定着確認！間隔【{next_interval}日】後に再出題します（+{exp_gain} EXP）"
    else:
        next_interval = 1
        next_retention = 35
        status = "要復習 🚨"
        exp_gain = 30
        msg = f"💪 復習した努力を評価！明日（1日後）にもう一度出題します（+{exp_gain} EXP）"

    cur.execute(
        "UPDATE weakness_db SET interval_days = ?, retention_rate = ?, status = ?, last_reviewed = ? WHERE id = ?",
        (next_interval, next_retention, status, today_str, weakness_id)
    )

    exp_log_id = f"L-EXP-{weakness_id}-{datetime.datetime.now().strftime('%Y%m%d%H%M%S')}"
    cur.execute(
        "INSERT INTO study_logs VALUES (?, ?, '復習特訓', ?, 0.25, 0.25, 1, ?)",
        (exp_log_id, today_str, f"【忘却復習】{topic_name}", exp_gain)
    )

    conn.commit()
    conn.close()
    sync_table_to_sheet("weakness_db")
    sync_table_to_sheet("study_logs")
    return next_interval, next_retention, msg


def local_add_weakness_record(data: dict) -> str:
    """重複しない連番IDを採番して weakness_db に新規登録する。"""
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT id FROM weakness_db")
    existing_ids = [r["id"] for r in cur.fetchall()]
    max_num = 100
    for wid in existing_ids:
        m = re.search(r"(\d+)$", str(wid))
        if m:
            max_num = max(max_num, int(m.group(1)))
    new_id = f"W-{max_num + 1}"

    today_str = datetime.date.today().strftime("%Y-%m-%d")
    cur.execute(
        "INSERT INTO weakness_db VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            new_id,
            data.get("subject", "数学I・A"),
            data.get("unit", "未分類単元"),
            data.get("topic", "問題メモ"),
            data.get("miss_reason", "誤答ポイント"),
            data.get("hint", "定義に立ち返って考えよう"),
            int(data.get("interval_days", 1)),
            data.get("last_reviewed", today_str),
            int(data.get("retention_rate", 50)),
            data.get("status", "復習待ち"),
        )
    )
    conn.commit()
    conn.close()
    sync_table_to_sheet("weakness_db")
    return new_id


def local_delete_weakness_record(weakness_id: str):
    """弱点レコードを1件削除する。"""
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM weakness_db WHERE id = ?", (weakness_id,))
    conn.commit()
    conn.close()
    sync_table_to_sheet("weakness_db")


def local_get_target_roadmap() -> pd.DataFrame:
    conn = get_db_connection()
    df = pd.read_sql_query("SELECT * FROM target_roadmap ORDER BY target_date ASC, id ASC", conn)
    conn.close()
    return df


def local_add_roadmap_item(category: str, title: str, target_date: str, progress_or_score: str, memo: str):
    """テスト予定・試験範囲目標を target_roadmap に追加する。"""
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO target_roadmap (category, title, target_date, progress_or_score, memo) VALUES (?, ?, ?, ?, ?)",
        (category, title, target_date, progress_or_score, memo)
    )
    conn.commit()
    conn.close()
    sync_table_to_sheet("target_roadmap")


def local_delete_roadmap_item(item_id: int):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM target_roadmap WHERE id = ?", (item_id,))
    conn.commit()
    conn.close()
    sync_table_to_sheet("target_roadmap")


def local_get_chat_history() -> list[dict]:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT role, content FROM chat_history ORDER BY id ASC")
    rows = cur.fetchall()
    conn.close()
    return [{"role": r["role"], "content": r["content"]} for r in rows]


def local_add_chat_message(role: str, content: str):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO chat_history (role, content, created_at) VALUES (?, ?, ?)",
        (role, content, datetime.datetime.now().isoformat())
    )
    conn.commit()
    conn.close()
    sync_table_to_sheet("chat_history")


def local_clear_chat_history():
    """チャット履歴を初期化し、最初の挨拶だけ残す。"""
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM chat_history")
    cur.execute(
        "INSERT INTO chat_history (role, content, created_at) VALUES (?, ?, ?)",
        ("assistant", DEFAULT_WELCOME_CHAT, datetime.datetime.now().isoformat())
    )
    conn.commit()
    conn.close()
    sync_table_to_sheet("chat_history")


def local_get_exam_records() -> pd.DataFrame:
    conn = get_db_connection()
    df = pd.read_sql_query("SELECT * FROM exam_records ORDER BY date ASC", conn)
    conn.close()
    return df


def local_add_exam_record(exam_name: str, date_str: str, math_dev: float, eng_dev: float, sci_dev: float, total_dev: float, school_rank: str, memo: str):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO exam_records (exam_name, date, math_dev, eng_dev, sci_dev, total_dev, school_rank, memo) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (exam_name, date_str, math_dev, eng_dev, sci_dev, total_dev, school_rank, memo)
    )
    conn.commit()
    conn.close()
    sync_table_to_sheet("exam_records")


def local_delete_exam_record(exam_id: int):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM exam_records WHERE id = ?", (exam_id,))
    conn.commit()
    conn.close()
    sync_table_to_sheet("exam_records")


def local_get_unit_progress(subject: str = None) -> pd.DataFrame:
    conn = get_db_connection()
    if subject:
        df = pd.read_sql_query("SELECT * FROM unit_progress WHERE subject = ? ORDER BY id ASC", conn, params=(subject,))
    else:
        df = pd.read_sql_query("SELECT * FROM unit_progress ORDER BY id ASC", conn)
    conn.close()
    if not df.empty and "focus_gold_ok" in df.columns:
        df["focus_gold_ok"] = df["focus_gold_ok"].astype(int).astype(bool)
    return df


def local_update_unit_progress(unit_id: int, status: str, focus_gold_ok: bool):
    conn = get_db_connection()
    cur = conn.cursor()
    today_str = datetime.date.today().strftime("%Y-%m-%d")
    cur.execute(
        "UPDATE unit_progress SET status = ?, focus_gold_ok = ?, updated_at = ? WHERE id = ?",
        (status, 1 if focus_gold_ok else 0, today_str, unit_id)
    )
    conn.commit()
    conn.close()
    sync_table_to_sheet("unit_progress")


def local_add_unit_progress(subject: str, unit_name: str, status: str = "未着手 ⚪", focus_gold_ok: bool = False):
    conn = get_db_connection()
    cur = conn.cursor()
    today_str = datetime.date.today().strftime("%Y-%m-%d")
    cur.execute(
        "INSERT INTO unit_progress (subject, unit_name, status, focus_gold_ok, updated_at) VALUES (?, ?, ?, ?, ?)",
        (subject, unit_name, status, 1 if focus_gold_ok else 0, today_str)
    )
    conn.commit()
    conn.close()
    sync_table_to_sheet("unit_progress")


def local_seed_demo_data():
    """体験用のサンプルデータを挿入する（本人が試したいときだけ明示的に呼ぶ）。"""
    today = datetime.date.today()
    today_str = today.strftime("%Y-%m-%d")
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("SELECT COUNT(*) FROM weakness_db")
    if cur.fetchone()[0] == 0:
        demo_w = [
            (
                "W-101", "数学I・A", "2次関数・不等式",
                "【サンプル】文字定数を含む2次関数の最大・最小（場合分け）",
                "軸 x = a が区間の外か中かの境界で、等号の付け方を迷った",
                "放物線の軸と定義域の中心 (p+q)/2 の位置関係を簡単な図で描いてみよう",
                1, (today - datetime.timedelta(days=1)).strftime("%Y-%m-%d"), 50, "復習待ち"
            ),
            (
                "W-102", "化学基礎", "物質量・化学反応式",
                "【サンプル】過不足のある化学反応式のモル計算",
                "反応前・変化量・反応後の3段表で係数の比を掛け忘れた",
                "係数比＝反応する mol の比。質量(g)や体積(L)をまず mol に直す",
                3, (today - datetime.timedelta(days=3)).strftime("%Y-%m-%d"), 45, "復習待ち"
            ),
        ]
        cur.executemany("INSERT INTO weakness_db VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", demo_w)

    cur.execute("SELECT COUNT(*) FROM study_logs")
    if cur.fetchone()[0] == 0:
        demo_logs = [
            (f"L-DEMO-{today_str}-1", today_str, "数学I・A", "【サンプル】Focus Gold 2次関数 2問", 1.0, 0.0, 0, 100),
            (f"L-DEMO-{today_str}-2", today_str, "化学基礎", "【サンプル】学校プリントのモル計算復習", 0.5, 0.0, 0, 60),
        ]
        cur.executemany("INSERT INTO study_logs VALUES (?, ?, ?, ?, ?, ?, ?, ?)", demo_logs)

    conn.commit()
    conn.close()
    sync_table_to_sheet("weakness_db")
    sync_table_to_sheet("study_logs")


def local_reset_all_user_data():
    """自分の記録（ログ・弱点・チャット・成績・メタ・単元進捗）を完全初期化する。"""
    conn = get_db_connection()
    cur = conn.cursor()
    for tbl in ["study_logs", "weakness_db", "chat_history", "app_meta", "exam_records"]:
        cur.execute(f"DELETE FROM {tbl}")
    cur.execute("UPDATE unit_progress SET status = '未着手 ⚪', focus_gold_ok = 0")
    cur.execute(
        "INSERT INTO chat_history (role, content, created_at) VALUES (?, ?, ?)",
        ("assistant", DEFAULT_WELCOME_CHAT, datetime.datetime.now().isoformat())
    )
    conn.commit()
    conn.close()
    for tbl in ["study_logs", "weakness_db", "chat_history", "app_meta", "exam_records", "unit_progress"]:
        sync_table_to_sheet(tbl)


def export_all_data_json() -> str:
    """全テーブルの内容をJSON文字列として書き出す。"""
    conn = get_db_connection()
    payload = {"exported_at": datetime.datetime.now().isoformat(), "tables": {}}
    for tbl in ALL_SYNC_TABLES:
        df = pd.read_sql_query(f"SELECT * FROM {tbl}", conn)
        payload["tables"][tbl] = df.to_dict(orient="records")
    conn.close()
    return json.dumps(payload, ensure_ascii=False, indent=2)


def import_all_data_json(json_str: str) -> tuple[bool, str]:
    """JSONバックアップから全テーブルを復元する。"""
    try:
        payload = json.loads(json_str)
        tables = payload.get("tables", {})
        if not isinstance(tables, dict) or not tables:
            return False, "有効なバックアップデータが見つかりませんでした。"
        conn = get_db_connection()
        cur = conn.cursor()
        for tbl in ALL_SYNC_TABLES:
            if tbl not in tables:
                continue
            rows = tables[tbl]
            cur.execute(f"DELETE FROM {tbl}")
            if rows:
                cols = list(rows[0].keys())
                placeholders = ", ".join(["?"] * len(cols))
                col_list = ", ".join(cols)
                vals = [tuple(r.get(c) for c in cols) for r in rows]
                cur.executemany(f"INSERT INTO {tbl} ({col_list}) VALUES ({placeholders})", vals)
        conn.commit()
        conn.close()
        for tbl in tables:
            sync_table_to_sheet(tbl)
        return True, "バックアップからデータを復元しました！"
    except Exception as e:
        return False, f"復元に失敗しました: {e}"


# ==========================================
# Gemini API モジュール（モデルフォールバック＆エラー可視化）
# ==========================================

def get_gemini_api_key() -> str:
    if st.session_state.get("gemini_api_key"):
        return st.session_state["gemini_api_key"]
    if os.environ.get("GEMINI_API_KEY"):
        return os.environ["GEMINI_API_KEY"]
    try:
        if hasattr(st, "secrets") and "GEMINI_API_KEY" in st.secrets:
            return st.secrets["GEMINI_API_KEY"]
    except Exception:
        pass
    return ""


def get_model_fallback_list() -> list[str]:
    """選択モデルを先頭に、利用可能候補モデルを重複なしで並べる。"""
    target_model = st.session_state.get("selected_gemini_model", "gemini-3.6-flash")
    base = [
        target_model,
        "gemini-3.6-flash",
        "gemini-3.5-flash-lite",
        "gemini-2.5-flash",
        "gemini-2.0-flash",
        "gemini-1.5-flash",
        "gemini-3.1-pro",
    ]
    seen = set()
    ordered = []
    for m in base:
        if m and m not in seen:
            seen.add(m)
            ordered.append(m)
    return ordered


def call_gemini(contents, system_instruction: Optional[str] = None, json_mode: bool = False) -> tuple[Optional[str], Optional[str]]:
    """
    テキストまたは画像＋テキストのマルチモーダル入力で Gemini API を呼び出す。
    戻り値: (成功時の応答テキスト, 失敗時のエラーメッセージ)
    """
    api_key = get_gemini_api_key()
    if not api_key:
        return None, "Gemini APIキーが未設定です。"
    if not HAS_GENAI:
        return None, "google-generativeai ライブラリが読み込めません。"

    genai.configure(api_key=api_key)
    last_error = None
    gen_config = {"response_mime_type": "application/json"} if json_mode else None

    for m_name in get_model_fallback_list():
        try:
            model = genai.GenerativeModel(
                model_name=m_name,
                system_instruction=system_instruction,
                generation_config=gen_config
            )
            resp = model.generate_content(contents)
            if resp and getattr(resp, "text", None):
                return resp.text, None
        except Exception as e:
            last_error = str(e)
            continue

    return None, last_error or "AIからの応答が空でした。"


def analyze_image_with_gemini_py(image_bytes: bytes, mime_type: str = "image/jpeg") -> tuple[Optional[dict], bool, Optional[str]]:
    """
    スマホ撮影写真から問題をOCR・誤答解析する。
    戻り値: (解析dict, APIが実際に動いたかbool, エラー文字列)
    """
    api_key = get_gemini_api_key()
    if not api_key or not HAS_GENAI:
        return None, False, None

    safe_mime = mime_type if mime_type and "/" in mime_type else "image/jpeg"
    prompt = """
    あなたは松江北高校 理数科（高校1年生）の学習サポートAIです。
    添付された画像は、生徒がスマホで撮影した「問題用紙・Focus Gold・ノート・答案」です。
    画像を読み取り、次のJSON形式のみで出力してください。

    【重要判定ルール】
    画像が勉強の問題・プリント・ノート・答案ではなく、風景や無関係なものの場合は、
    {"is_study_material": false, "message": "画像内に勉強の問題やノートが見当たりません。問題やノートの写真を撮影してください。"} のみを返してください。

    【勉強の問題・答案の場合の出力JSON】
    {
      "is_study_material": true,
      "subject": "科目名（数学I・A、化学基礎、物理基礎、英語 など）",
      "unit": "単元名（例: 2次関数と不等式、物質量と化学反応式、運動の法則 など）",
      "topic": "具体的な論点・問題テーマ（例: 文字定数を含む2次関数の最大最小）",
      "miss_reason": "間違えやすいポイントや答案から読み取れるつまずき原因",
      "hint": "本人が自力で解くための着眼点ヒント（答えそのものではなく考え方のカギ）",
      "focus_gold_ref": "関連する単元・確認したい基本例題の目安",
      "interval_days": 1,
      "retention_rate": 50
    }
    """
    image_part = {"mime_type": safe_mime, "data": image_bytes}
    text, err = call_gemini([prompt, image_part], json_mode=True)
    if text is None:
        return None, True, err

    try:
        clean = re.sub(r"^```json\s*", "", text.strip())
        clean = re.sub(r"\s*```$", "", clean)
        start = clean.find("{")
        end = clean.rfind("}")
        if start != -1 and end != -1:
            clean = clean[start:end + 1]
        return json.loads(clean), True, None
    except Exception as parse_err:
        return None, True, f"解析結果の読み取りに失敗しました ({parse_err})"


def safe_eval_math(formula: str) -> float:
    """高校生の記法（^ を累乗として扱う等）に対応した安全な数式評価。"""
    normalized = formula.strip().replace("×", "*").replace("÷", "/").replace("^", "**")
    allowed_names = {
        "math": math,
        "sqrt": math.sqrt,
        "sin": math.sin,
        "cos": math.cos,
        "tan": math.tan,
        "log": math.log,
        "log10": math.log10,
        "pi": math.pi,
        "e": math.e,
        "abs": abs,
    }
    return eval(normalized, {"__builtins__": {}}, allowed_names)


def build_printable_test_html(df_questions: pd.DataFrame, include_hint: bool) -> str:
    """ブラウザでそのまま綺麗にA4印刷できる単体HTMLテスト用紙を生成する。"""
    today_jp = datetime.date.today().strftime("%Y年%m月%d日")
    q_count = len(df_questions)
    per_score = round(100 / q_count, 1) if q_count > 0 else 0
    cards = []
    for idx, (_, q_row) in enumerate(df_questions.iterrows(), start=1):
        qid = html.escape(str(q_row.get("id", f"Q-{idx}")))
        sub = html.escape(str(q_row.get("subject", "科目")))
        unit = html.escape(str(q_row.get("unit", "単元")))
        topic = html.escape(str(q_row.get("topic", "問題テーマ")))
        miss = html.escape(str(q_row.get("miss_reason", "")))
        hint = html.escape(str(q_row.get("hint", "")))
        hint_html = f'<div class="hint">💡 ヒント: {hint}</div>' if include_hint else ""
        cards.append(f"""
        <div class="q-block">
            <div class="q-head">【第{idx}問】 [{sub}] {unit} <span class="qid">({qid})</span></div>
            <div class="q-topic">{topic}</div>
            <div class="q-miss">前回のつまずき: {miss}</div>
            {hint_html}
            <div class="answer-box">【解答・途中式スペース】</div>
        </div>
        """)
    return f"""<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="UTF-8">
<title>週末弱点復習テスト ({today_jp})</title>
<style>
  @page {{ size: A4; margin: 14mm; }}
  body {{ font-family: 'Hiragino Sans', 'Noto Sans JP', sans-serif; color: #1e293b; font-size: 10.5pt; line-height: 1.5; }}
  .header {{ border-bottom: 2px solid #1e293b; padding-bottom: 8px; margin-bottom: 14px; display: flex; justify-content: space-between; align-items: flex-end; }}
  .title {{ font-size: 14pt; font-weight: bold; }}
  .meta {{ font-size: 9pt; color: #475569; }}
  .q-block {{ border: 1px solid #cbd5e1; border-radius: 6px; padding: 10px 12px; margin-bottom: 12px; page-break-inside: avoid; }}
  .q-head {{ font-weight: bold; font-size: 10.5pt; color: #0f172a; margin-bottom: 4px; }}
  .qid {{ font-weight: normal; color: #64748b; font-size: 9pt; }}
  .q-topic {{ font-weight: bold; margin-bottom: 3px; }}
  .q-miss {{ font-size: 9pt; color: #64748b; margin-bottom: 6px; }}
  .hint {{ font-size: 9pt; background: #f1f5f9; padding: 5px 8px; border-radius: 4px; margin-bottom: 6px; }}
  .answer-box {{ border: 1.5px dashed #94a3b8; border-radius: 4px; min-height: 110px; padding: 8px; color: #94a3b8; font-size: 8.5pt; }}
  .print-btn {{ margin-bottom: 12px; padding: 8px 16px; background: #2563eb; color: #fff; border: none; border-radius: 6px; cursor: pointer; font-weight: bold; }}
  @media print {{ .no-print {{ display: none; }} }}
</style>
</head>
<body>
  <button class="print-btn no-print" onclick="window.print()">🖨️ この用紙をA4で印刷 / PDF保存</button>
  <div class="header">
    <div>
      <div class="title">週末 弱点総復習テスト</div>
      <div class="meta">実施日: {today_jp} ｜ 全{q_count}問（目安 {max(q_count * 15, 15)}分 / 1問あたり約{per_score}点）</div>
    </div>
    <div class="meta">得点: ______ / 100</div>
  </div>
  {"".join(cards)}
</body>
</html>"""


# ==========================================
# サイドバー: 設定 & バックアップ & 安心コントロール
# ==========================================
with st.sidebar:
    st.title("🎓 AI Study Partner")
    st.caption("松江北高 理数科 学習パートナー")

    st.divider()

    # 1. Gemini API 設定
    st.subheader("🤖 AI接続ステータス")
    gemini_key_input = st.text_input(
        "Gemini API Key:",
        value=get_gemini_api_key(),
        type="password",
        help="環境変数やSecretsで設定済みなら入力不要です"
    )
    if gemini_key_input:
        st.session_state["gemini_api_key"] = gemini_key_input
        st.success("🟢 Gemini API 接続中", icon="✨")
    else:
        st.warning("🟡 APIキー未設定（AI機能を使うにはキー設定が必要です）")

    model_options = {
        "gemini-3.6-flash": "3.6 Flash（普段使いにおすすめ ⚡）",
        "gemini-3.5-flash-lite": "3.5 Flash-Lite（すばやく回答 🚀）",
        "gemini-3.1-pro": "3.1 Pro（難問の深掘り 🧠）",
        "gemini-4-argon": "4 Argon（高度な課題用）",
        "gemini-2.5-flash": "2.5 Flash（安定フォールバック）",
    }
    selected_model_key = st.selectbox(
        "🧠 稼働モデル選択:",
        options=list(model_options.keys()),
        format_func=lambda k: model_options[k],
        index=0,
        help="応答エラーが出た場合は自動で他のモデルにもフォールバックします"
    )
    st.session_state["selected_gemini_model"] = selected_model_key

    st.divider()

    # 2. 知識検索基盤: NotebookLM 連携（自走用）
    st.subheader("📚 自分専用 NotebookLM")
    st.caption("自分で重要だと思ったプリントやFocus GoldのPDFを入れて育てる自分だけの図書館です。")
    notebooklm_url = st.text_input(
        "自分のNotebookLM URL:",
        value=st.session_state.get("notebooklm_url", DEFAULT_NOTEBOOKLM_URL),
        help="NotebookLMで自分のノートブックを作ったら、そのURLをここに貼ると1タップで開けます"
    )
    st.session_state["notebooklm_url"] = notebooklm_url
    st.link_button("🚀 NotebookLMを開く", notebooklm_url or DEFAULT_NOTEBOOKLM_URL, use_container_width=True)

    st.divider()

    # 3. データ保存 & バックアップ & リセット
    st.subheader("💾 データ保存＆安心設定")
    is_sheets_connected = get_spreadsheet() is not None
    if is_sheets_connected:
        st.success("🟢 クラウド自動同期: 有効 (Googleスプレッドシート)", icon="☁️")
    else:
        st.info("💾 ローカルDB保存中 (クラウド未連携)")
        st.caption("※Streamlit Cloudでは再起動でリセットされる場合があるため、下のバックアップやスプレッドシート連携が安心です。")

    with st.expander("📊 バックアップ・スプレッドシート・初期化"):
        input_sheet = st.text_input(
            "スプレッドシートID または URL（任意）",
            value=st.session_state.get("spreadsheet_input", DEFAULT_SPREADSHEET_ID),
        )
        current_sheet_id = extract_spreadsheet_id(input_sheet)
        st.session_state["spreadsheet_id"] = current_sheet_id
        st.session_state["spreadsheet_input"] = input_sheet

        if is_sheets_connected:
            c_sync1, c_sync2 = st.columns(2)
            with c_sync1:
                if st.button("⬇️ シートから読込", use_container_width=True):
                    ok, cnt = pull_sheets_to_sqlite(force=True)
                    if ok:
                        st.toast(f"☁️ {cnt}シートを同期しました！")
                        st.rerun()
            with c_sync2:
                if st.button("⬆️ シートへ保存", use_container_width=True):
                    ok_cnt = sum(1 for t in ALL_SYNC_TABLES if sync_table_to_sheet(t))
                    st.toast(f"☁️ {ok_cnt}テーブルをシートに保存しました！")

        st.markdown("---")
        st.download_button(
            "📥 全データをJSONで保存",
            data=export_all_data_json(),
            file_name=f"study_backup_{datetime.date.today().strftime('%Y%m%d')}.json",
            mime="application/json",
            use_container_width=True
        )
        restore_file = st.file_uploader("📤 JSONバックアップから復元", type=["json"], key="restore_json")
        if restore_file is not None:
            if st.button("🔄 このバックアップで復元する", use_container_width=True):
                ok, msg = import_all_data_json(restore_file.getvalue().decode("utf-8"))
                if ok:
                    st.toast(msg)
                    st.rerun()
                else:
                    st.error(msg)

        st.markdown("---")
        if st.button("👀 サンプル問題を入れて試す", use_container_width=True):
            local_seed_demo_data()
            st.toast("お試し用のサンプル問題を少し追加しました！")
            st.rerun()

        if st.button("🗑️ 全データを消去してゼロから始める", use_container_width=True):
            local_reset_all_user_data()
            st.toast("すべての記録をリセットしました！")
            st.rerun()

    st.divider()
    st.caption(f"📅 本日: {datetime.date.today().strftime('%Y年%m月%d日')}")

# ==========================================
# データの読み込み & ステータス
# ==========================================
df_roadmap = local_get_target_roadmap()
df_weakness = local_get_weakness_db()
df_logs = local_get_study_logs()

today_str = datetime.date.today().strftime("%Y-%m-%d")
today_logs = df_logs[df_logs["date"] == today_str] if not df_logs.empty and "date" in df_logs.columns else pd.DataFrame()
total_today_exp = int(today_logs[today_logs["completed"] == True]["exp_earned"].sum()) if not today_logs.empty and "exp_earned" in today_logs.columns else 0
total_today_hours = float(today_logs[today_logs["completed"] == True]["target_hours"].sum()) if not today_logs.empty and "target_hours" in today_logs.columns else 0.0

with st.sidebar:
    st.subheader("⚡ 本日の記録")
    streak_count = local_get_streak_days()
    is_checked_out = local_get_meta("last_checkout_date") == today_str
    st.metric(label="連続チェックアウト", value=f"{streak_count}日", delta="本日記録済 ✅" if is_checked_out else "まだ未記録")
    st.metric(label="本日獲得EXP", value=f"{total_today_exp} EXP")
    st.metric(label="本日の完了時間", value=f"{total_today_hours:.1f} 時間")

# ==========================================
# メイン画面ヘッダー & はじめてガイド
# ==========================================
st.title("AI学習パートナー 🎓")
st.caption("松江北高 理数科 1年｜強制ゼロ・自分で選ぶ自走サポートアプリ")

with st.expander("👋 はじめての方へ（30秒ガイド：このアプリで何ができる？）", expanded=False):
    st.markdown("""
    - **毎日使わなくてもOK**：まずは **「💬 24時間質問部屋」** で1問だけ聞いてみたり、**「🔄 弱点克服」** で間違えた問題を1枚撮るだけで十分です。
    - **中身は自分のもの**：何を入れて何をやるかは全部あなたが決めます。最初から入っていたテスト予定や単元表も、自由に追加・削除できます。
    - **やり直したいときは**：左メニューの **「💾 データ保存＆安心設定」** からいつでもワンクリックで全消去・ゼロリセットできます。
    """)

# タブ構成（普段使いやすい順番：ダッシュボード・質問部屋・弱点復習・作戦会議・ロードマップ）
tab_dash, tab_chat, tab_weak, tab_plan, tab_road = st.tabs([
    "🏠 本日のダッシュボード",
    "💬 24時間質問部屋",
    "🔄 弱点克服＆復習ドリル",
    "🎯 今日の作戦会議",
    "📈 全体ロードマップ"
])

# ==========================================
# タブ1: 🏠 本日のダッシュボード
# ==========================================
with tab_dash:
    st.header("🏠 本日のダッシュボード")

    total_accumulated_exp = int(df_logs[df_logs["completed"] == True]["exp_earned"].sum()) if not df_logs.empty and "exp_earned" in df_logs.columns else 0
    level = 1 + (total_accumulated_exp // 300)
    current_level_exp = total_accumulated_exp % 300

    exp_col1, exp_col2, exp_col3 = st.columns([1, 2, 1])
    with exp_col1:
        st.metric("現在のレベル", f"Lv. {level}")
    with exp_col2:
        st.write(f"**累計EXP**: {total_accumulated_exp:,} EXP（次のレベルまであと {300 - current_level_exp} EXP）")
        st.progress(min(max(current_level_exp / 300, 0.0), 1.0))
    with exp_col3:
        target_today_hours = float(today_logs["target_hours"].sum()) if not today_logs.empty and "target_hours" in today_logs.columns else 0.0
        pct_today = int(total_today_hours / target_today_hours * 100) if target_today_hours > 0 else 0
        st.metric("今日の実績時間", f"{total_today_hours:.1f}h / {target_today_hours:.1f}h", delta=f"{pct_today}% 達成")

    st.markdown("---")
    st.subheader("📋 今日やることリスト")

    # 1行でサッとタスク追加できるクイックフォーム
    with st.form("quick_add_task_form", clear_on_submit=True):
        qc1, qc2, qc3, qc4 = st.columns([1.4, 3, 1, 1.2])
        with qc1:
            q_sub = st.selectbox("科目", ["数学I・A", "数学II・B", "化学基礎", "物理基礎", "英語", "国語・情報", "その他"], label_visibility="collapsed")
        with qc2:
            q_name = st.text_input("タスク", placeholder="今日やることを1つ入力（例: 化学プリントP.3終わらせる）", label_visibility="collapsed")
        with qc3:
            q_hrs = st.number_input("時間(h)", min_value=0.25, max_value=8.0, value=0.5, step=0.25, label_visibility="collapsed")
        with qc4:
            submitted_quick = st.form_submit_button("➕ 追加", use_container_width=True)
        if submitted_quick:
            if q_name.strip():
                local_add_single_task(q_sub, q_name.strip(), q_hrs, exp=int(q_hrs * 80))
                st.toast(f"タスクを追加しました: {q_name.strip()}")
                st.rerun()
            else:
                st.warning("やることを入力してください。")

    if today_logs.empty:
        st.info("💡 **今日のタスクはまだありません。** 上の欄に1つだけ入力するか、**「🎯 今日の作戦会議」** タブからまとめて時間割を作れます。")
        if st.button("👀 お試し標準タスク（放課後バランス）を入れてみる"):
            default_tasks = [
                {"subject": "数学I・A", "task_name": "Focus Gold 例題演習 (1.5h)", "hours": 1.5, "exp": 120},
                {"subject": "化学基礎", "task_name": "モル計算・化学反応式 演習 (1.0h)", "hours": 1.0, "exp": 80},
                {"subject": "英語", "task_name": "単語帳・英文解釈 (0.5h)", "hours": 0.5, "exp": 50},
                {"subject": "復習ドリル", "task_name": "弱点復習 1〜2問 (0.5h)", "hours": 0.5, "exp": 50},
            ]
            local_set_today_plan_tasks(default_tasks)
            st.toast("今日の標準タスクをセットしました！")
            st.rerun()
    else:
        col_t1, col_t2 = st.columns([2, 1])
        completed_flags = []
        with col_t1:
            for idx, row in today_logs.iterrows():
                log_id = str(row.get("log_id", f"LOG-{idx}"))
                task_label = f"【{row.get('subject', '未設定')}】{row.get('task_name', '')}（{row.get('target_hours', 0)}h / +{row.get('exp_earned', 50)} EXP）"
                is_done = bool(row.get("completed", False))
                tc1, tc2 = st.columns([9, 1])
                with tc1:
                    checked = st.checkbox(task_label, value=is_done, key=f"task_{log_id}")
                with tc2:
                    if st.button("🗑️", key=f"del_task_{log_id}", help="このタスクを削除"):
                        local_delete_task(log_id)
                        st.rerun()

                if checked != is_done:
                    local_update_task_completed(log_id, checked)
                    st.toast(f"💾 保存しました: {row.get('task_name', '')[:20]}")
                    st.rerun()
                completed_flags.append(checked)

        with col_t2:
            with st.container(border=True):
                st.markdown("**今日の達成度**")
                done_count = sum(completed_flags)
                total_count = len(completed_flags)
                st.write(f"完了タスク: **{done_count} / {total_count}**")
                st.progress(done_count / total_count if total_count > 0 else 0.0)
                if done_count == total_count and total_count > 0:
                    st.success("🎉 本日の全タスク達成！おつかれさま！")
                else:
                    st.caption("1つ終わるごとにチェックを入れてOK。")

    # 夜の振り返り（タスク0件の日でも「1問解いた日」として振り返れるように常時利用可能に）
    st.markdown("---")
    with st.expander("🌙 1日の振り返り＆記録（寝る前1分）", expanded=not today_logs.empty):
        checkout_note = st.text_area(
            "✍️ 今日のメモ（できたこと・引っかかったこと・明日やることなど）:",
            value=local_get_meta("today_checkout_note", ""),
            placeholder="例: 今日は化学プリントを終わらせた。明日は数学の2次関数を少し見直したい。"
        )
        saved_feedback = local_get_meta("today_checkout_feedback", "")

        if st.button("🌙 今日の記録を保存してAIからひとこと受け取る", type="primary", use_container_width=True):
            done_cnt_co = int(today_logs[today_logs["completed"] == True].shape[0]) if not today_logs.empty else 0
            total_cnt_co = int(today_logs.shape[0]) if not today_logs.empty else 0
            with st.spinner("コメントを作成中..."):
                if get_gemini_api_key():
                    sys_prompt = """
                    あなたは松江北高校理数科（高1）の勉強をサポートする、落ち着いた優しいメンターです。
                    生徒の今日の学習時間・メモを読み、上から目線や過剰なプレッシャーにならず、
                    今日やったことへの素直な労いと、明日に向けた短い前向きなコメントを2〜3行で返してください。
                    """
                    prompt = (
                        f"完了タスク: {done_cnt_co}/{total_cnt_co}\n"
                        f"学習時間: {total_today_hours}時間\n"
                        f"獲得EXP: {total_today_exp} EXP\n"
                        f"メモ: {checkout_note or '（記入なし）'}"
                    )
                    ai_feedback, err = call_gemini(prompt, sys_prompt)
                    if err:
                        st.warning(f"AIコメント取得に失敗したため簡易メッセージを表示します: {err}")
                else:
                    ai_feedback = None

                if not ai_feedback:
                    ai_feedback = f"今日もおつかれさまでした！（獲得: +{total_today_exp} EXP / {total_today_hours:.1f}時間） 寝ている間に記憶が整理されるので、今夜はゆっくり休んでくださいね。"

                new_streak = local_checkout_today(checkout_note, ai_feedback)
                st.toast(f"🌙 今日の記録を保存しました！（連続記録: {new_streak}日）")
                st.rerun()

        if saved_feedback:
            with st.chat_message("assistant", avatar="🧑‍🏫"):
                st.markdown(saved_feedback)


# ==========================================
# タブ2: 💬 24時間質問部屋（写真質問 + モード切替 + 文脈連動）
# ==========================================
with tab_chat:
    st.header("💬 24時間質問部屋")
    st.caption("言葉で説明しづらい数式・図形・化学式は、そのまま写真を添付して質問できます。")

    chat_ctrl1, chat_ctrl2, chat_ctrl3 = st.columns([2.2, 2.2, 1])
    with chat_ctrl1:
        answer_mode = st.radio(
            "AIの答え方モード:",
            ["💡 ヒントで導く（ソクラテス式）", "📖 サクッと解説（答えも知りたい）"],
            horizontal=True
        )
    with chat_ctrl2:
        use_weakness_ctx = st.checkbox("弱点DBの記録を文脈に含める", value=True, help="登録している苦手単元を踏まえて答えます")
    with chat_ctrl3:
        if st.button("🧹 会話リセット", use_container_width=True):
            local_clear_chat_history()
            st.toast("会話履歴をリセットしました")
            st.rerun()

    chat_logs = local_get_chat_history()
    for msg in chat_logs:
        avatar = "🧑‍🎓" if msg["role"] == "user" else "🏛️"
        with st.chat_message(msg["role"], avatar=avatar):
            st.markdown(msg["content"])

    with st.expander("📸 問題の写真・スクショを添付して質問する（任意）", expanded=False):
        chat_img_src = st.radio("写真の読み込み方法:", ["🖼️ アルバム・ファイルから選ぶ", "📷 カメラで撮影する"], horizontal=True, key="chat_img_src")
        if chat_img_src == "📷 カメラで撮影する":
            chat_image = st.camera_input("問題の写真を撮る", key="chat_cam")
        else:
            chat_image = st.file_uploader("画像を選ぶ", type=["jpg", "jpeg", "png", "webp"], key="chat_up")
        if chat_image is not None:
            st.image(chat_image, caption="次の質問と一緒にAIへ送信されます", width=280)

    if user_prompt := st.chat_input("質問を入力してください（写真だけのときは「これの解き方を教えて」など）"):
        user_display = f"{user_prompt}\n\n*(📸 画像添付あり)*" if chat_image is not None else user_prompt
        local_add_chat_message("user", user_display)
        with st.chat_message("user", avatar="🧑‍🎓"):
            st.markdown(user_display)

        with st.spinner("回答を作成中..."):
            if not get_gemini_api_key():
                st.error("⚠️ Gemini APIキーが設定されていないため、AIからの回答を生成できません。左メニュー（サイドバー）の『AI接続ステータス』を確認してください。")
            else:
                if "サクッと解説" in answer_mode:
                    style_rule = """
                    1. 生徒はまず答え・方針・解説をしっかり知りたい状態なので、結論や途中式を省略せず分かりやすく解説してください。
                    2. 最後に「なぜこの考え方が大事か」「テストでミスしないポイント」を1〜2行で添えてください。
                    """
                else:
                    style_rule = """
                    1. すぐ答えを全部出さず、まず考え方の糸口や「どこに注目するか」を問いかけてヒントを出してください。
                    2. ただし生徒が「答えを教えて」「それでもわからない」と2回目以降に求めてきた場合は、出し惜しみせず丁寧に答えと解説まで教えてください。
                    """

                weakness_ctx = ""
                if use_weakness_ctx and not df_weakness.empty:
                    recent_topics = ", ".join(df_weakness["topic"].dropna().astype(str).tail(5).tolist())
                    weakness_ctx = f"\n参考：現在この生徒が弱点リストに登録しているテーマ: {recent_topics}"

                sys_prompt = f"""
                あなたは松江北高校 理数科（高1）の学習をサポートする分かりやすいAIメンターです。
                【回答ルール】
                {style_rule}
                3. 数式は見やすい LaTeX 記法（$...$ や $$...$$）を使ってください。
                4. 高圧的にならず、話しかけやすい丁寧な口調で回答してください。
                {weakness_ctx}
                """

                recent_history = "\n".join([f"{m['role']}: {m['content']}" for m in chat_logs[-12:]])
                text_payload = f"これまでの対話履歴:\n{recent_history}\n\n生徒の今回の質問:\n{user_prompt}"

                if chat_image is not None:
                    safe_mime = chat_image.type if chat_image.type and "/" in chat_image.type else "image/jpeg"
                    contents = [text_payload, {"mime_type": safe_mime, "data": chat_image.getvalue()}]
                else:
                    contents = text_payload

                response, err = call_gemini(contents, system_instruction=sys_prompt)
                if err:
                    st.error(f"AI呼び出しエラー: {err}")
                elif response:
                    local_add_chat_message("assistant", response)
                    with st.chat_message("assistant", avatar="🏛️"):
                        st.markdown(response)
                    st.rerun()


# ==========================================
# タブ3: 🔄 弱点克服＆復習ドリル
# ==========================================
with tab_weak:
    st.header("🔄 弱点克服＆復習ドリル")
    st.caption("自分で重要だと思った問題だけを登録 → 忘れるタイミングで再表示 → A4テスト用紙に印刷。")

    # 1. 問題登録（カメラOCR or 手入力）
    with st.expander("📸 間違えた問題・重要問題を登録する（写真OCR ＆ 手入力）", expanded=df_weakness.empty):
        reg_mode = st.radio("登録方法:", ["📷 写真からAI自動登録", "✍️ 自分で手入力して登録"], horizontal=True)

        if reg_mode == "📷 写真からAI自動登録":
            img_source = st.radio("画像の選び方:", ["🖼️ アルバムから選択", "📷 カメラで撮影"], horizontal=True, key="ocr_src")
            if img_source == "📷 カメラで撮影":
                target_image_file = st.camera_input("問題の写真を撮影", key="ocr_cam")
            else:
                target_image_file = st.file_uploader("画像を選択", type=["jpg", "jpeg", "png", "webp"], key="ocr_up")

            if target_image_file is not None:
                st.image(target_image_file, caption="選択された画像", width=340)
                if st.button("🔍 Gemini で問題を読み取り・分析する", type="primary"):
                    with st.spinner("画像を解析中..."):
                        img_bytes = target_image_file.getvalue()
                        analysis_result, is_live_api, err_msg = analyze_image_with_gemini_py(img_bytes, target_image_file.type)
                        if not is_live_api:
                            st.error("⚠️ Gemini APIキーが未設定のため、写真解析を実行できません。左メニューの『AI接続ステータス』を確認してください。")
                        elif err_msg:
                            st.error(f"画像OCR解析エラー: {err_msg}")
                        elif analysis_result and not analysis_result.get("is_study_material", True):
                            st.warning(f"⚠️ {analysis_result.get('message', '勉強の問題やノートが見つかりませんでした。')}")
                        elif analysis_result:
                            st.session_state["latest_ocr_analysis"] = analysis_result
                            st.success("✅ 画像解析が完了しました！内容を確認・編集して保存できます。")

            if "latest_ocr_analysis" in st.session_state:
                res = st.session_state["latest_ocr_analysis"]
                with st.form("confirm_ocr_form"):
                    st.markdown("#### 📋 解析結果（必要なら直してから登録できます）")
                    ed_sub = st.text_input("科目", value=str(res.get("subject", "数学I・A")))
                    ed_unit = st.text_input("単元", value=str(res.get("unit", "")))
                    ed_topic = st.text_input("問題テーマ", value=str(res.get("topic", "")))
                    ed_miss = st.text_area("つまずき・注意点", value=str(res.get("miss_reason", "")))
                    ed_hint = st.text_area("解き方のヒント", value=str(res.get("hint", "")))
                    c_s1, c_s2 = st.columns(2)
                    with c_s1:
                        save_ocr = st.form_submit_button("💾 弱点リストに保存", type="primary", use_container_width=True)
                    with c_s2:
                        discard_ocr = st.form_submit_button("✖️ 破棄する", use_container_width=True)

                    if save_ocr:
                        new_wid = local_add_weakness_record({
                            "subject": ed_sub,
                            "unit": ed_unit,
                            "topic": ed_topic,
                            "miss_reason": ed_miss,
                            "hint": ed_hint,
                            "interval_days": 1,
                            "retention_rate": 50,
                        })
                        del st.session_state["latest_ocr_analysis"]
                        st.toast(f"弱点問題 {new_wid} を登録しました！")
                        st.rerun()
                    if discard_ocr:
                        del st.session_state["latest_ocr_analysis"]
                        st.rerun()
        else:
            with st.form("manual_weakness_form", clear_on_submit=True):
                mc1, mc2 = st.columns(2)
                with mc1:
                    m_sub = st.selectbox("科目", ["数学I・A", "数学II・B", "化学基礎", "物理基礎", "英語", "国語・情報"])
                    m_unit = st.text_input("単元", placeholder="例: 2次関数 / 化学反応式")
                with mc2:
                    m_topic = st.text_input("問題名・ページなど", placeholder="例: Focus Gold 例題65 / プリントNo.4 問2")
                    m_days = st.selectbox("最初の復習タイミング", [1, 3, 7], format_func=lambda d: f"{d}日後")
                m_miss = st.text_input("間違えた理由・注意点", placeholder="例: 場合分けの等号の位置が逆だった")
                m_hint = st.text_input("自分へのヒント", placeholder="例: 定義域の真ん中で分ける")
                if st.form_submit_button("💾 手入力で登録する", type="primary", use_container_width=True):
                    if m_topic.strip():
                        wid = local_add_weakness_record({
                            "subject": m_sub,
                            "unit": m_unit.strip() or "未分類",
                            "topic": m_topic.strip(),
                            "miss_reason": m_miss.strip() or "解き直し記録",
                            "hint": m_hint.strip() or "基本定義から確認する",
                            "interval_days": m_days,
                            "retention_rate": 50,
                        })
                        st.toast(f"登録しました ({wid})")
                        st.rerun()
                    else:
                        st.warning("問題名・テーマを入力してください。")

    st.markdown("---")

    # 2. 忘却曲線ドリル（「今日やる分」と「待機/完了分」を明確に分離）
    st.subheader("📚 エビングハウス忘却曲線ドリル")
    if df_weakness.empty:
        st.info("まだ弱点問題は登録されていません。上の「📸 間違えた問題・重要問題を登録する」から1問登録するか、左メニューからサンプルを試せます。")
    else:
        due_rows = []
        waiting_rows = []
        for _, row in df_weakness.iterrows():
            is_due, days_left = compute_next_review_info(row)
            if is_due:
                due_rows.append((row, days_left))
            else:
                waiting_rows.append((row, days_left))

        st.markdown(f"#### 🔥 今日復習すべき問題（{len(due_rows)} 件）")
        if not due_rows:
            st.success("🎉 今日やるべき復習問題はすべて完了しています！")
        else:
            w_cols = st.columns(2)
            for i, (row, _) in enumerate(due_rows):
                w_id = str(row.get("id", f"W-{i}"))
                with w_cols[i % 2]:
                    with st.container(border=True):
                        retention = int(row.get("retention_rate") or 50)
                        badge_icon = "🚨" if retention < 50 else "⏰"
                        render_badge(f"間隔: {row.get('interval_days', 1)}日 (定着度 {retention}%)", icon=badge_icon)
                        st.markdown(f"#### 【{row.get('subject', '')}】{row.get('topic', '')}")
                        st.caption(f"単元: {row.get('unit', '')} ｜ ID: `{w_id}` ｜ 状態: `{row.get('status', '復習待ち')}`")
                        st.write(f"**注意点**: {row.get('miss_reason', '')}")

                        with st.expander("📝 ヒントを見る ＆ 自己評価で次回復習日を更新"):
                            st.write(f"**ヒント**: {row.get('hint', '')}")
                            st.link_button("📖 NotebookLMで自分の教材を検索", st.session_state.get("notebooklm_url", DEFAULT_NOTEBOOKLM_URL), use_container_width=True)
                            st.markdown("---")
                            ev_c1, ev_c2, ev_c3 = st.columns(3)
                            with ev_c1:
                                if st.button("🟢 完璧\n(+120 EXP)", key=f"btn_p_{w_id}", use_container_width=True):
                                    _, _, msg = local_evaluate_weakness_review(w_id, "perfect")
                                    st.toast(msg)
                                    st.rerun()
                            with ev_c2:
                                if st.button("🟡 ギリギリ\n(+60 EXP)", key=f"btn_g_{w_id}", use_container_width=True):
                                    _, _, msg = local_evaluate_weakness_review(w_id, "good")
                                    st.toast(msg)
                                    st.rerun()
                            with ev_c3:
                                if st.button("🔴 解けず\n(明日へ)", key=f"btn_h_{w_id}", use_container_width=True):
                                    _, _, msg = local_evaluate_weakness_review(w_id, "hard")
                                    st.toast(msg)
                                    st.rerun()
                            if st.button("🗑️ この問題をリストから削除", key=f"del_w_{w_id}", use_container_width=True):
                                local_delete_weakness_record(w_id)
                                st.toast(f"{w_id} を削除しました")
                                st.rerun()

        if waiting_rows:
            with st.expander(f"📅 次回復習待ち・マスター済み（{len(waiting_rows)} 件）", expanded=False):
                for row, days_left in waiting_rows:
                    w_id = str(row.get("id"))
                    wc1, wc2, wc3 = st.columns([5, 2, 1])
                    with wc1:
                        st.write(f"**【{row.get('subject')}】{row.get('topic')}**（{row.get('status')}）")
                    with wc2:
                        if days_left >= 900:
                            st.caption("🎓 完全定着済み")
                        else:
                            st.caption(f"あと {days_left} 日後に再出題")
                    with wc3:
                        if st.button("🗑️", key=f"del_wait_{w_id}"):
                            local_delete_weakness_record(w_id)
                            st.rerun()

    st.markdown("---")

    # 3. 補助ツール類（スマホ縦スクロール負担を減らすため折りたたみ）
    with st.expander("🧮 Python 自己検算ツール（2次関数グラフ・モル計算）", expanded=False):
        check_mode = st.radio("検算モード:", ["2次関数の軸・頂点・最大最小", "モル計算・数式計算"], horizontal=True)
        if check_mode == "2次関数の軸・頂点・最大最小":
            st.markdown("**関数 $y = ax^2 + bx + c$ と定義域 $p \\le x \\le q$ を入力:**")
            qc1, qc2, qc3, qc4, qc5 = st.columns(5)
            with qc1:
                val_a = st.number_input("a", value=1.0, step=0.5)
            with qc2:
                val_b = st.number_input("b", value=-4.0, step=0.5)
            with qc3:
                val_c = st.number_input("c", value=1.0, step=0.5)
            with qc4:
                dom_p = st.number_input("左端 p", value=0.0, step=0.5)
            with qc5:
                dom_q = st.number_input("右端 q", value=3.0, step=0.5)

            if val_a == 0:
                st.error("2次関数なので a は 0 以外を入力してください。")
            elif dom_p >= dom_q:
                st.error("定義域は p < q となるように入力してください。")
            else:
                vx = -val_b / (2 * val_a)
                vy = val_a * (vx ** 2) + val_b * vx + val_c
                d_val = (val_b ** 2) - 4 * val_a * val_c
                yp = val_a * (dom_p ** 2) + val_b * dom_p + val_c
                yq = val_a * (dom_q ** 2) + val_b * dom_q + val_c
                candidates = [(dom_p, yp), (dom_q, yq)]
                if dom_p <= vx <= dom_q:
                    candidates.append((vx, vy))
                min_pt = min(candidates, key=lambda pt: pt[1])
                max_pt = max(candidates, key=lambda pt: pt[1])

                rc1, rc2 = st.columns(2)
                with rc1:
                    st.write(f"・**頂点**: `({vx:.2f}, {vy:.2f})` / **軸**: `x = {vx:.2f}`")
                    st.write(f"・**判別式 D**: `{d_val:.2f}`")
                    st.write(f"・**最小値**: `{min_pt[1]:.2f}` (x = {min_pt[0]:.2f})")
                    st.write(f"・**最大値**: `{max_pt[1]:.2f}` (x = {max_pt[0]:.2f})")
                with rc2:
                    xs = np.linspace(min(dom_p - 1.0, vx - 1.5), max(dom_q + 1.0, vx + 1.5), 100)
                    ys = val_a * (xs ** 2) + val_b * xs + val_c
                    st.line_chart(pd.DataFrame({"x": xs, "y": ys}).set_index("x"), height=200)
        else:
            st.caption("べき乗は `^` でも `**` でも使えます（例: `(5.6 / 22.4) * 6.02e23`、`2^10`）")
            calc_formula = st.text_input("計算式:", value="(5.6 / 22.4) * 6.02e23")
            try:
                calc_result = safe_eval_math(calc_formula)
                st.success(f"**検算結果**: `{calc_result}`")
            except Exception as e:
                st.error(f"数式エラー: {e}")

    with st.expander("🧠 ファインマンモード（自分の言葉で説明 → AI採点）", expanded=False):
        st.caption("「中学生にも伝わるように自分の言葉で説明できれば本当に理解できている」という練習です。")
        topics_from_db = df_weakness["topic"].tolist() if not df_weakness.empty else ["文字定数を含む2次関数の最大・最小"]
        feynman_topic = st.selectbox("解説するテーマ:", topics_from_db)
        user_explanation = st.text_area("自分の言葉で説明を書いてみてください:", height=120)
        if st.button("📤 AIに説明をチェックしてもらう", type="primary"):
            if not user_explanation.strip():
                st.warning("説明を入力してからボタンを押してください。")
            elif not get_gemini_api_key():
                st.error("⚠️ Gemini APIキーが未設定のため採点できません。")
            else:
                with st.spinner("採点中..."):
                    sys_prompt = """
                    あなたは高校1年生の理解を深める優しい家庭教師です。
                    生徒が自分の言葉で説明した内容を評価し、以下を簡潔に返してください：
                    1. 理解度スコア: XX / 100点
                    2. 良かった点（わかりやすい表現や核心を突いた部分）
                    3. テスト答案にするときに抜けやすい注意点
                    """
                    feedback, err = call_gemini(f"テーマ: {feynman_topic}\n説明: {user_explanation}", sys_prompt)
                    if err:
                        st.error(f"AIエラー: {err}")
                    elif feedback:
                        with st.chat_message("assistant", avatar="🧑‍🏫"):
                            st.markdown(feedback)

    with st.expander("🖨️ 週末弱点総復習テスト（A4印刷用HTML / Markdown生成）", expanded=False):
        t_col1, t_col2, t_col3 = st.columns([1.5, 1.5, 1])
        with t_col1:
            test_scope = st.selectbox("出題対象:", ["復習待ち・要復習のみ（推奨）", "登録済みの全問題"])
        with t_col2:
            avail_subs = ["すべての科目"] + sorted(list(set(df_weakness["subject"].dropna().tolist()))) if not df_weakness.empty else ["すべての科目"]
            subj_filter = st.selectbox("科目:", avail_subs)
        with t_col3:
            hint_in_paper = st.selectbox("ヒント:", ["記載しない（実力テスト）", "記載する"])

        target_df = df_weakness.copy() if not df_weakness.empty else pd.DataFrame()
        if not target_df.empty:
            if test_scope == "復習待ち・要復習のみ（推奨）":
                filtered = target_df[target_df["status"].isin(["復習待ち", "要復習 🚨", "要復習"])]
                target_df = filtered if not filtered.empty else target_df
            if subj_filter != "すべての科目":
                target_df = target_df[target_df["subject"] == subj_filter]

        st.write(f"📝 出題数: **{len(target_df)} 問**")
        if not target_df.empty:
            html_paper = build_printable_test_html(target_df, include_hint=(hint_in_paper == "記載する"))
            md_lines = [f"# 週末弱点総復習テスト ({today_str})\n"]
            for q_idx, (_, q_row) in enumerate(target_df.iterrows(), start=1):
                md_lines.append(f"### 【第{q_idx}問】[{q_row.get('subject')}] {q_row.get('unit')} ({q_row.get('id')})\n- テーマ: {q_row.get('topic')}\n- 注意点: {q_row.get('miss_reason')}\n\n【解答欄】\n\n---\n")

            dl_c1, dl_c2 = st.columns(2)
            with dl_c1:
                st.download_button(
                    "🖨️ A4印刷用HTMLをダウンロード（PCで開いてCmd+P）",
                    data=html_paper,
                    file_name=f"weekend_test_{datetime.date.today().strftime('%Y%m%d')}.html",
                    mime="text/html",
                    type="primary",
                    use_container_width=True
                )
            with dl_c2:
                st.download_button(
                    "📥 Markdown形式でダウンロード",
                    data="\n".join(md_lines),
                    file_name=f"weekend_test_{datetime.date.today().strftime('%Y%m%d')}.md",
                    mime="text/markdown",
                    use_container_width=True
                )


# ==========================================
# タブ4: 🎯 今日の作戦会議
# ==========================================
with tab_plan:
    st.header("🎯 今日の作戦会議（Today's Strategy）")
    st.caption("使いたい日だけ使えばOK。今日の時間とやりたい宿題を入れると、バランス時間割を自動で組めます。")

    col_i1, col_i2, col_i3 = st.columns(3)
    with col_i1:
        target_hours = st.slider("🎯 今日やる目標時間 (時間)", min_value=0.5, max_value=12.0, value=3.0, step=0.5)
    with col_i2:
        study_style = st.selectbox(
            "⚡ 今日のテーマ",
            [
                "バランス型（数学・英語・化学を均等に）",
                "数学・理科 集中型（理数科目を優先）",
                "弱点復習 集中型（忘却ドリル＋解き直し）",
            ]
        )
    with col_i3:
        condition = st.select_slider(
            "🧠 今の疲労度・気分",
            options=["疲れ気味 🥱", "ふつう ☕", "集中できそう ⚡", "休日ガッツリ 🔥"],
            value="ふつう ☕"
        )

    custom_goal_memo = st.text_input(
        "✍️ 今日絶対にやりたい宿題・テスト範囲メモ（任意）:",
        placeholder="例: 明日提出の化学プリント / Focus Gold 例題65〜70"
    )

    condition_multipliers = {
        "疲れ気味 🥱": 0.85,
        "ふつう ☕": 1.0,
        "集中できそう ⚡": 1.15,
        "休日ガッツリ 🔥": 1.3,
    }
    c_mul = condition_multipliers.get(condition, 1.0)

    # 宿題メモがある場合は目標時間から優先枠を確保（合計が target_hours を超えないように）
    has_memo = bool(custom_goal_memo and custom_goal_memo.strip())
    memo_hours = min(1.0, round(target_hours * 0.4, 1)) if has_memo else 0.0
    rem_hours = max(round(target_hours - memo_hours, 1), 0.5)

    def build_plan_tasks(style_key: str) -> tuple[list[dict], int]:
        if style_key == "A":
            ratios = [("数学I・A", "数学 演習", 0.40), ("英語", "英語 単語・精読", 0.25), ("化学基礎", "化学 問題演習", 0.20), ("復習ドリル", "弱点復習", 0.15)]
            rate = 80
        elif style_key == "B":
            ratios = [("数学I・A", "Focus Gold・数学演習", 0.50), ("物理基礎", "物理 力学など演習", 0.25), ("化学基礎", "化学 計算演習", 0.25)]
            rate = 90
        else:
            ratios = [("弱点特訓", "忘却曲線ドリル解き直し", 0.45), ("英語", "英文法・単語復習", 0.30), ("化学基礎", "基礎事項・用語確認", 0.25)]
            rate = 75

        tasks = []
        total_exp = int(target_hours * rate * c_mul)
        if has_memo:
            memo_exp = int(memo_hours * rate * c_mul)
            tasks.append({
                "subject": "最優先課題",
                "task_name": f"【宿題・最優先】{custom_goal_memo.strip()}",
                "hours": memo_hours,
                "exp": memo_exp
            })
        for sub, label, r in ratios:
            hrs = round(max(rem_hours * r, 0.25), 2)
            tasks.append({
                "subject": sub,
                "task_name": f"{label} ({hrs}h)",
                "hours": hrs,
                "exp": int(hrs * rate * c_mul)
            })
        return tasks, sum(t["exp"] for t in tasks)

    tasks_a, exp_a = build_plan_tasks("A")
    tasks_b, exp_b = build_plan_tasks("B")
    tasks_c, exp_c = build_plan_tasks("C")

    c_head, c_btn = st.columns([3, 1])
    with c_head:
        st.subheader(f"📋 時間割プラン候補（合計約 {target_hours} 時間）")
    with c_btn:
        if st.button("✨ Geminiに相談する", use_container_width=True):
            if not get_gemini_api_key():
                st.warning("⚠️ Gemini APIキーが未設定のためアドバイスを取得できません。")
            else:
                with st.spinner("アドバイスを作成中..."):
                    prompt = (
                        f"生徒: 高1理数科\n目標時間: {target_hours}時間\nテーマ: {study_style}\n"
                        f"コンディション: {condition}\n宿題・課題メモ: {custom_goal_memo or 'なし'}\n"
                        "この条件で効率よく進めるコツを優しく3行で教えてください。"
                    )
                    res_text, err = call_gemini(prompt)
                    if err:
                        st.error(f"AI呼び出しエラー: {err}")
                    elif res_text:
                        st.session_state["custom_ai_plan"] = res_text

    if "custom_ai_plan" in st.session_state:
        with st.container(border=True):
            st.markdown("#### 🌟 AIからのワンポイントアドバイス")
            st.markdown(st.session_state["custom_ai_plan"])

    p1, p2, p3 = st.columns(3)
    plan_cards = [
        (p1, "🅰️ プランA: バランス型", "全科目を少しずつ前進", tasks_a, exp_a),
        (p2, "🅱️ プランB: 数学・理科 集中", "理数科目の演習を重点強化", tasks_b, exp_b),
        (p3, "🅲 プランC: 弱点復習メイン", "間違い直しと基礎固め", tasks_c, exp_c),
    ]
    for col, title, desc, tlist, tot_e in plan_cards:
        with col:
            with st.container(border=True):
                st.markdown(f"### {title}")
                st.caption(desc)
                for t in tlist:
                    st.markdown(f"- **{t['subject']}**: {t['task_name']}")
                st.metric("獲得予定EXP", f"+{tot_e} EXP")

    default_radio_idx = 0 if "バランス" in study_style else 1 if "数学・理科" in study_style else 2
    selected_plan = st.radio(
        "ダッシュボードにセットするプラン:",
        ["プランA（バランス型）", "プランB（数学・理科集中）", "プランC（弱点復習メイン）"],
        index=default_radio_idx,
        horizontal=True
    )

    if st.button("🚀 このプランを「本日のダッシュボード」にセットする", type="primary", use_container_width=True):
        chosen_tasks = tasks_a if "プランA" in selected_plan else tasks_b if "プランB" in selected_plan else tasks_c
        local_set_today_plan_tasks(chosen_tasks)
        st.toast(f"『{selected_plan}』を今日のダッシュボードにセットしました！")
        st.rerun()


# ==========================================
# タブ5: 📈 全体ロードマップ＆進捗分析
# ==========================================
with tab_road:
    st.header("📈 全体ロードマップ＆進捗分析")
    st.caption("これからの試験日程・直近14日の実学習時間・テスト成績・単元進捗をまとめて管理します。")

    # 1. カウントダウン（今後予定されている試験をすべて表示 + 新規登録フォーム）
    st.subheader("⏳ 今後のテスト・模試カウントダウン")
    exams = df_roadmap[df_roadmap["category"] == "exam"] if not df_roadmap.empty else pd.DataFrame()
    today_dt = datetime.date.today()

    upcoming_exams = []
    past_exams = []
    for _, row in exams.iterrows():
        try:
            t_dt = datetime.datetime.strptime(str(row["target_date"]), "%Y-%m-%d").date()
            diff_d = (t_dt - today_dt).days
            if diff_d >= 0:
                upcoming_exams.append((row, diff_d))
            else:
                past_exams.append((row, diff_d))
        except Exception:
            upcoming_exams.append((row, None))

    if upcoming_exams:
        for start_idx in range(0, len(upcoming_exams), 4):
            chunk = upcoming_exams[start_idx:start_idx + 4]
            cols = st.columns(len(chunk))
            for c_idx, (row, diff_d) in enumerate(chunk):
                with cols[c_idx]:
                    d_text = f"あと {diff_d} 日" if diff_d is not None else "日程未定"
                    st.metric(label=f"{row.get('title', '')} ({row.get('target_date', '')})", value=d_text, delta=row.get("progress_or_score", ""))
                    if row.get("memo"):
                        st.caption(str(row.get("memo")))
    else:
        st.info("今後のテスト予定がありません。下のフォームからテスト日程や試験範囲を登録できます。")

    with st.expander("📝 テスト予定・試験範囲を自分で追加 / 管理する", expanded=False):
        with st.form("add_roadmap_form", clear_on_submit=True):
            rm_c1, rm_c2 = st.columns(2)
            with rm_c1:
                rm_title = st.text_input("テスト・イベント名", placeholder="例: 学年末テスト / 1月進研模試")
                rm_date = st.date_input("開始日", value=today_dt + datetime.timedelta(days=14))
            with rm_c2:
                rm_goal = st.text_input("目標・一言メモ", placeholder="例: 数学80点以上 / 範囲を2周する")
                rm_scope = st.text_area("試験範囲メモ（教科書P・プリント番号など）", placeholder="例: 数I 三角比、化学基礎 モル〜酸塩基、Focus Gold 例題80〜110", height=80)
            if st.form_submit_button("💾 予定・範囲を追加する", type="primary"):
                if rm_title.strip():
                    local_add_roadmap_item("exam", rm_title.strip(), rm_date.strftime("%Y-%m-%d"), rm_goal.strip() or "目標設定", rm_scope.strip())
                    st.toast(f"『{rm_title.strip()}』を追加しました！")
                    st.rerun()
                else:
                    st.warning("テスト名を入力してください。")

        if not exams.empty:
            st.markdown("---")
            st.caption("登録済みの日程一覧（削除可能）")
            for _, r_row in exams.iterrows():
                rc1, rc2, rc3 = st.columns([4, 3, 1])
                with rc1:
                    st.write(f"**{r_row.get('title')}** ({r_row.get('target_date')})")
                with rc2:
                    st.caption(str(r_row.get("memo") or "-"))
                with rc3:
                    if st.button("🗑️", key=f"del_rm_{r_row.get('id')}"):
                        local_delete_roadmap_item(int(r_row.get("id")))
                        st.rerun()

    st.markdown("---")

    # 2. 実データに基づく学習バーンダウンチャート
    st.subheader("📉 直近14日間の実学習時間トラッカー")
    st.caption("架空の数値ではなく、あなたがダッシュボード等で完了チェックを入れた実際の学習時間をもとに描画します。")

    sprint_target = 35.0
    sprint_days = 14
    ideal_per_day = sprint_target / sprint_days
    start_date = today_dt - datetime.timedelta(days=6)

    completed_by_date = {}
    if not df_logs.empty:
        done_df = df_logs[df_logs["completed"] == True]
        if not done_df.empty:
            completed_by_date = done_df.groupby("date")["target_hours"].sum().to_dict()

    b_dates, b_ideal, b_actual = [], [], []
    cum_hours = 0.0
    for idx in range(sprint_days):
        cur_dt = start_date + datetime.timedelta(days=idx)
        cur_key = cur_dt.strftime("%Y-%m-%d")
        b_dates.append(cur_dt.strftime("%m/%d"))
        b_ideal.append(round(max(sprint_target - ((idx + 1) * ideal_per_day), 0.0), 1))
        if cur_dt <= today_dt:
            cum_hours += float(completed_by_date.get(cur_key, 0.0))
            b_actual.append(round(max(sprint_target - cum_hours, 0.0), 1))
        else:
            b_actual.append(None)

    burndown_df = pd.DataFrame({
        "日付": b_dates,
        "目標ペース残時間 (Ideal)": b_ideal,
        "実際の残時間 (Actual)": b_actual
    }).set_index("日付")
    st.line_chart(burndown_df)
    st.caption(f"この期間（過去6日＋今日）の累計完了時間: **{cum_hours:.1f} 時間** / 14日間目標 {sprint_target:.0f} 時間")

    st.markdown("---")

    # 3. 模試・テスト成績推移
    st.subheader("📊 模試・定期テスト成績推移")
    df_exams = local_get_exam_records()
    MED_BORDER = 68.0

    if df_exams.empty:
        st.info("まだ成績は登録されていません。模試やテスト結果が返ってきたら、下のフォームから自分の記録を残せます。")
    else:
        latest_exam = df_exams.iloc[-1]
        m_c1, m_c2, m_c3, m_c4 = st.columns(4)
        with m_c1:
            st.metric("直近 総合偏差値", f"{latest_exam['total_dev']:.1f}", delta=f"{latest_exam['total_dev'] - MED_BORDER:+.1f} (目安68)")
        with m_c2:
            st.metric("数学偏差値", f"{latest_exam['math_dev']:.1f}")
        with m_c3:
            st.metric("理科偏差値", f"{latest_exam['sci_dev']:.1f}")
        with m_c4:
            st.metric("英語偏差値", f"{latest_exam['eng_dev']:.1f}")

        chart_exams = df_exams.copy()
        chart_exams["医学部目安(68)"] = MED_BORDER
        chart_df = chart_exams[["date", "math_dev", "eng_dev", "sci_dev", "total_dev", "医学部目安(68)"]].rename(columns={
            "math_dev": "数学", "eng_dev": "英語", "sci_dev": "理科", "total_dev": "総合"
        }).set_index("date")
        st.line_chart(chart_df)

        with st.container(border=True):
            st.markdown(f"**直近記録**: 『{latest_exam['exam_name']}』({latest_exam['date']}) ｜ 順位: `{latest_exam['school_rank']}`")
            if latest_exam["memo"]:
                st.write(f"メモ: {latest_exam['memo']}")

    with st.expander("➕ 新しい模試・テスト結果を記録する", expanded=False):
        with st.form("add_exam_form", clear_on_submit=True):
            in_name = st.text_input("テスト・模試名:", placeholder="例: 1月 進研模試")
            in_date = st.date_input("実施日:", value=today_dt)
            ec1, ec2, ec3, ec4 = st.columns(4)
            with ec1:
                in_math = st.number_input("数学 偏差値:", value=60.0, step=0.5)
            with ec2:
                in_eng = st.number_input("英語 偏差値:", value=60.0, step=0.5)
            with ec3:
                in_sci = st.number_input("理科 偏差値:", value=60.0, step=0.5)
            with ec4:
                in_tot = st.number_input("総合 偏差値:", value=60.0, step=0.5)
            in_rank = st.text_input("順位・判定メモ:", placeholder="例: 学年 ○位")
            in_memo = st.text_area("振り返りメモ:", placeholder="できたこと・次への課題")
            if st.form_submit_button("💾 成績を保存"):
                if in_name.strip():
                    local_add_exam_record(in_name.strip(), in_date.strftime("%Y-%m-%d"), in_math, in_eng, in_sci, in_tot, in_rank, in_memo)
                    st.toast(f"『{in_name.strip()}』を記録しました！")
                    st.rerun()
                else:
                    st.warning("テスト名を入力してください。")

    st.markdown("---")

    # 4. 単元別マスター進捗マップ
    st.subheader("📚 単元別マスター進捗マップ")
    st.caption("学校の授業や手持ちの問題集で終わった単元を自分のペースでチェックできます。")

    df_all_units = local_get_unit_progress()
    if not df_all_units.empty:
        total_units_count = len(df_all_units)
        fg_mastered_count = int(df_all_units["focus_gold_ok"].sum())
        overall_pct = (fg_mastered_count / total_units_count) if total_units_count > 0 else 0.0

        u_m1, u_m2 = st.columns([1, 2])
        with u_m1:
            st.metric("マスター済み単元", f"{fg_mastered_count} / {total_units_count}", delta=f"{int(overall_pct * 100)}%")
        with u_m2:
            st.progress(overall_pct)

        subjects_present = list(dict.fromkeys(df_all_units["subject"].tolist()))
        unit_tabs = st.tabs(subjects_present)
        status_options = ["未着手 ⚪", "学習中 🟡", "一通り完了 🔵", "Focus Goldマスター 🎓"]

        for subj_name, target_tab in zip(subjects_present, unit_tabs):
            with target_tab:
                subj_df = df_all_units[df_all_units["subject"] == subj_name]
                for _, u_row in subj_df.iterrows():
                    uid = int(u_row["id"])
                    uname = str(u_row["unit_name"])
                    ustatus = str(u_row["status"])
                    ufg = bool(u_row["focus_gold_ok"])

                    col_u1, col_u2, col_u3 = st.columns([3, 2, 1.5])
                    with col_u1:
                        st.write(f"**{uname}**")
                    with col_u2:
                        current_idx = status_options.index(ustatus) if ustatus in status_options else 0
                        new_status = st.selectbox(
                            "ステータス", status_options, index=current_idx,
                            key=f"status_sel_{uid}", label_visibility="collapsed"
                        )
                    with col_u3:
                        new_fg = st.checkbox("マスター済 🎓", value=ufg, key=f"fg_chk_{uid}")

                    if new_status != ustatus or new_fg != ufg:
                        local_update_unit_progress(uid, new_status, new_fg)
                        st.toast(f"💾 『{uname}』を更新しました")
                        st.rerun()

        with st.expander("➕ 新しい単元・英語や情報の項目を追加する", expanded=False):
            with st.form("add_unit_form", clear_on_submit=True):
                a_sub = st.selectbox("科目:", ["数学I・A", "数学II・B 先取り", "物理基礎", "化学基礎", "英語", "国語・情報"])
                a_name = st.text_input("単元名・教材名:", placeholder="例: 英語 関係代名詞 / ターゲット1900 1〜500")
                a_stat = st.selectbox("初期状態:", status_options)
                a_fg = st.checkbox("マスター済み")
                if st.form_submit_button("💾 追加する"):
                    if a_name.strip():
                        local_add_unit_progress(a_sub, a_name.strip(), a_stat, a_fg)
                        st.toast(f"『{a_name.strip()}』を追加しました！")
                        st.rerun()
                    else:
                        st.warning("単元名を入力してください。")
