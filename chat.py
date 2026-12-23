import json
import os
from datetime import datetime

import psycopg2
import streamlit as st
from openai import OpenAI
from pypdf import PdfReader

st.set_page_config(page_title="AI法考助手", page_icon="⚖️", layout="wide")

# ================== 配置 ==================
# 团队注册邀请码，正式交付前可以改掉
TEAM_INVITE_CODE = "fakao2026"

try:
    api_key = st.secrets["DEEPSEEK_API_KEY"]
except Exception:
    api_key = os.getenv("DEEPSEEK_API_KEY", "")

try:
    DATABASE_URL = st.secrets["DATABASE_URL"]
except Exception:
    DATABASE_URL = os.getenv("DATABASE_URL", "")

client = OpenAI(
    api_key=api_key,
    base_url="https://api.deepseek.com"
)

SYSTEM_PROMPT = """你是一位资深的法学专家，也是经验丰富的法考辅导老师。
你精通民法、刑法、行政法、诉讼法等法考科目，熟悉现行法律条文、司法解释和法考命题规律。

回答要求：
1. 先给明确结论；
2. 再解释法理和依据的法条/司法解释；
3. 结合案例或法考常见陷阱说明；
4. 语言通俗、逻辑清晰、条理分明，适合零基础考生理解；
5. 主观题回答要按“结论—法律依据—案件分析—总结”的结构；
6. 不确定或存在争议的问题要说明观点争议，不要编造法条。
最后可以适当提醒易错点或记忆口诀。"""

HISTORY_FILE = "chat_history.json"
KB_FILE = "kb.json"

# ================== 通用函数 ==================
def load_json(path, default):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return default
    return default

def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def split_text(text, chunk_size=600, overlap=100):
    chunks = []
    start = 0
    while start < len(text):
        chunk = text[start:start + chunk_size].strip()
        if chunk:
            chunks.append(chunk)
        start += chunk_size - overlap
    return chunks

def search_kb(query, kb, top_k=4):
    if not kb:
        return []
    terms = set()
    q = query.strip()
    for i in range(len(q)):
        terms.add(q[i])
        if i + 1 < len(q):
            terms.add(q[i:i + 2])
    scored = []
    for item in kb:
        text = item.get("text", "")
        score = 0
        for t in terms:
            if len(t) >= 2 or ('\u4e00' <= t <= '\u9fff'):
                if t in text:
                    score += 1
        if score > 0:
            scored.append((score, item))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [item for _, item in scored[:top_k]]

# ================== Neon PostgreSQL 数据库 ==================
def get_conn():
    if not DATABASE_URL:
        st.error("没有配置 DATABASE_URL，请在 Secrets 里添加 Neon 连接串。")
        st.stop()
    return psycopg2.connect(DATABASE_URL)

def init_team_db():
    conn = get_conn()
    c = conn.cursor()

    c.execute("""
        CREATE TABLE IF NOT EXISTS users (
            username TEXT PRIMARY KEY,
            password TEXT,
            role TEXT
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS tasks (
            id SERIAL PRIMARY KEY,
            title TEXT,
            content TEXT,
            assigned_to TEXT,
            status TEXT,
            checkin_text TEXT,
            checkin_time TEXT,
            created_at TEXT
        )
    """)

    c.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS study_minutes INTEGER DEFAULT 0")
    c.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS feeling TEXT")
    c.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS flowers INTEGER DEFAULT 0")

    default_users = [
        ("admin", "admin123", "admin"),
    ]
    for u in default_users:
        c.execute(
            "INSERT INTO users (username, password, role) VALUES (%s, %s, %s) ON CONFLICT (username) DO NOTHING",
            u
        )

    conn.commit()
    conn.close()

def calc_flowers(study_minutes):
    flowers = 1
    if study_minutes >= 60:
        flowers += 2
    elif study_minutes >= 30:
        flowers += 1
    return min(flowers, 3)

init_team_db()

# ================== 侧边栏导航 ==================
with st.sidebar:
    st.title("功能导航")
    page = st.radio("切换页面", ["⚖️ AI法考助手", "🗂️ 团队工作台"])

# ================== 页面1：AI法考助手 ==================
if page == "⚖️ AI法考助手":
    st.title("我的法考 AI 辅导助手")

    if "messages" not in st.session_state:
        saved = load_json(HISTORY_FILE, [])
        if saved and isinstance(saved, list):
            st.session_state.messages = saved
            st.session_state.messages[0] = {"role": "system", "content": SYSTEM_PROMPT}
        else:
            st.session_state.messages = [{"role": "system", "content": SYSTEM_PROMPT}]

    if "kb" not in st.session_state:
        st.session_state.kb = load_json(KB_FILE, [])

    if "processed_files" not in st.session_state:
        st.session_state.processed_files = []

    with st.sidebar:
        st.divider()
        st.header("AI 设置")

        mode = st.selectbox(
            "法考功能模式",
            ["自由问答", "出选择题", "批改主观题", "总结易错点"]
        )

        uploaded_files = st.file_uploader(
            "上传法考资料（PDF / TXT，可多选）",
            type=["pdf", "txt"],
            accept_multiple_files=True
        )

        if uploaded_files:
            changed = False
            for uploaded_file in uploaded_files:
                file_key = f"{uploaded_file.name}_{uploaded_file.size}"
                if file_key in st.session_state.processed_files:
                    continue

                if uploaded_file.name.lower().endswith(".pdf"):
                    reader = PdfReader(uploaded_file)
                    text = "\n".join([(page_obj.extract_text() or "") for page_obj in reader.pages])
                else:
                    text = uploaded_file.read().decode("utf-8", errors="ignore")

                if len(text.strip()) < 10:
                    st.warning(f"{uploaded_file.name} 没读出文字，可能是扫描版 PDF。")
                else:
                    chunks = split_text(text)
                    for chunk in chunks:
                        st.session_state.kb.append({
                            "source": uploaded_file.name,
                            "text": chunk
                        })
                    st.session_state.processed_files.append(file_key)
                    changed = True
                    st.success(f"已加入知识库：{uploaded_file.name}（{len(chunks)} 段）")

            if changed:
                save_json(KB_FILE, st.session_state.kb)

        source_count = len(set(item.get("source", "") for item in st.session_state.kb))
        st.caption(f"知识库：{source_count} 个文件，共 {len(st.session_state.kb)} 个片段")

        if st.button("清空对话"):
            st.session_state.messages = [{"role": "system", "content": SYSTEM_PROMPT}]
            save_json(HISTORY_FILE, st.session_state.messages)
            st.rerun()

        if st.button("清空知识库"):
            st.session_state.kb = []
            st.session_state.processed_files = []
            save_json(KB_FILE, [])
            st.rerun()

    for msg in st.session_state.messages:
        if msg["role"] != "system":
            with st.chat_message(msg["role"]):
                st.write(msg["content"])

    question = st.chat_input("请输入你的法考问题...")

    if question:
        st.session_state.messages.append({"role": "user", "content": question})
        save_json(HISTORY_FILE, st.session_state.messages)
        with st.chat_message("user"):
            st.write(question)

        mode_prompts = {
            "自由问答": "",
            "出选择题": "请针对我提到的知识点出一道法考选择题，给出 A/B/C/D 选项。先不要公布答案和解析，等我回答后再讲解。",
            "批改主观题": "请按法考主观题采分点批改我的回答，指出漏掉的结论、法条依据和案情分析，并给出规范答题示范。",
            "总结易错点": "请总结这个知识点的法考常见易错点、易混淆点和记忆口诀。"
        }

        extra = mode_prompts[mode]

        matched = search_kb(question, st.session_state.kb, top_k=4)
        if matched:
            refs = "\n\n".join(
                f"【来源：{item['source']}】\n{item['text']}" for item in matched
            )
            extra += "\n\n以下是知识库中检索到的参考资料，请优先结合资料回答，并注明参考来源：\n" + refs

        send_messages = st.session_state.messages.copy()
        send_messages[0] = {
            "role": "system",
            "content": SYSTEM_PROMPT + "\n\n当前任务要求：" + extra
        }

        response = client.chat.completions.create(
            model="deepseek-chat",
            messages=send_messages,
            stream=True
        )

        with st.chat_message("assistant"):
            answer = st.write_stream(response)

        st.session_state.messages.append({"role": "assistant", "content": answer})
        save_json(HISTORY_FILE, st.session_state.messages)

# ================== 页面2：团队工作台 ==================
else:
    st.title("🗂️ 团队工作台")

    if "work_user" not in st.session_state:
        st.session_state.work_user = None

    with st.sidebar:
        st.divider()
        if st.session_state.work_user:
            uinfo = st.session_state.work_user
            st.write(f"当前用户：**{uinfo['username']}**")
            st.caption("角色：管理员" if uinfo["role"] == "admin" else "角色：成员")

            with st.expander("修改我的密码"):
                old_pwd = st.text_input("当前密码", type="password", key="self_old_pwd")
                new_pwd = st.text_input("新密码", type="password", key="self_new_pwd")
                new_pwd2 = st.text_input("确认新密码", type="password", key="self_new_pwd2")
                if st.button("保存新密码", key="self_change_pwd_btn"):
                    if not old_pwd or not new_pwd or not new_pwd2:
                        st.warning("请填写完整")
                    elif new_pwd != new_pwd2:
                        st.warning("两次新密码不一致")
                    else:
                        conn_tmp = get_conn()
                        c_tmp = conn_tmp.cursor()
                        c_tmp.execute(
                            "SELECT username FROM users WHERE username=%s AND password=%s",
                            (uinfo["username"], old_pwd)
                        )
                        ok = c_tmp.fetchone()
                        if not ok:
                            conn_tmp.close()
                            st.error("当前密码不正确")
                        else:
                            c_tmp.execute(
                                "UPDATE users SET password=%s WHERE username=%s",
                                (new_pwd, uinfo["username"])
                            )
                            conn_tmp.commit()
                            conn_tmp.close()
                            st.success("密码已修改，请重新登录")
                            st.session_state.work_user = None
                            st.rerun()

            if st.button("退出工作台"):
                st.session_state.work_user = None
                st.rerun()

    if st.session_state.work_user is None:
        login_tab, reg_tab = st.tabs(["🔐 登录", "📝 新成员注册"])

        with login_tab:
            st.subheader("请登录")
            username = st.text_input("账号", key="login_username")
            password = st.text_input("密码", type="password", key="login_password")

            if st.button("登录工作台", key="login_btn"):
                conn = get_conn()
                c = conn.cursor()
                c.execute("SELECT username, role FROM users WHERE username=%s AND password=%s", (username, password))
                row = c.fetchone()
                conn.close()

                if row:
                    st.session_state.work_user = {"username": row[0], "role": row[1]}
                    st.rerun()
                else:
                    st.error("账号或密码错误")

        with reg_tab:
            st.subheader("新成员注册")
            st.caption(f"注册需要团队邀请码（默认：{TEAM_INVITE_CODE}，正式使用可改代码里的值）")

            with st.form("register_form", clear_on_submit=True):
                reg_username = st.text_input("设置账号（英文/数字，不要空格）")
                reg_password = st.text_input("设置密码", type="password")
                reg_password2 = st.text_input("确认密码", type="password")
                reg_code = st.text_input("团队邀请码")
                reg_submit = st.form_submit_button("注册账号")

                if reg_submit:
                    u = reg_username.strip()
                    p = reg_password.strip()
                    p2 = reg_password2.strip()
                    code = reg_code.strip()

                    if not u or not p:
                        st.warning("账号和密码不能为空")
                    elif p != p2:
                        st.warning("两次密码不一致")
                    elif code != TEAM_INVITE_CODE:
                        st.error("团队邀请码不正确")
                    else:
                        conn = get_conn()
                        c = conn.cursor()
                        c.execute("SELECT 1 FROM users WHERE username=%s", (u,))
                        exists = c.fetchone()
                        if exists:
                            conn.close()
                            st.error("这个账号已被注册，请换一个")
                        else:
                            c.execute(
                                "INSERT INTO users (username, password, role) VALUES (%s, %s, 'member')",
                                (u, p)
                            )
                            conn.commit()
                            conn.close()
                            st.success("注册成功，请到『登录』标签页登录")

    else:
        work_user = st.session_state.work_user
        conn = get_conn()
        c = conn.cursor()

        if work_user["role"] == "admin":
            tab1, tab2 = st.tabs(["📋 任务管理", "👥 成员管理"])

            # ---------- 管理员：任务管理 ----------
            with tab1:
                st.subheader("布置任务")

                c.execute("SELECT username FROM users WHERE role='member' ORDER BY username")
                members = [r[0] for r in c.fetchall()]

                if not members:
                    st.warning("当前还没有普通成员，成员可自己注册，或管理员在『成员管理』添加。")
                else:
                    with st.form("add_task_form"):
                        assigned_to = st.selectbox("分配给成员", members)
                        title = st.text_input("任务标题")
                        content = st.text_area("任务要求/说明")
                        submitted = st.form_submit_button("发布任务")

                        if submitted:
                            if not title.strip():
                                st.warning("任务标题不能为空")
                            else:
                                c.execute(
                                    "INSERT INTO tasks (title, content, assigned_to, status, created_at) VALUES (%s, %s, %s, %s, %s)",
                                    (title, content, assigned_to, "待打卡", datetime.now().strftime("%Y-%m-%d %H:%M"))
                                )
                                conn.commit()
                                st.success("任务已发布")
                                st.rerun()

                st.divider()
                st.subheader("成员小红花统计")

                c.execute("""
                    SELECT assigned_to, COALESCE(SUM(flowers), 0) AS total_flowers, COUNT(*) AS done_count
                    FROM tasks
                    WHERE status = '已打卡'
                    GROUP BY assigned_to
                    ORDER BY total_flowers DESC
                """)
                flower_rows = c.fetchall()

                if not flower_rows:
                    st.info("还没有打卡记录")
                else:
                    for username, total_flowers, done_count in flower_rows:
                        st.write(f"🌸 **{username}**：共获得 **{total_flowers} 朵小红花**（已完成 {done_count} 次打卡）")

                st.divider()
                st.subheader("所有任务与打卡情况")

                c.execute("""
                    SELECT id, title, content, assigned_to, status, study_minutes, feeling, flowers, checkin_time, created_at
                    FROM tasks ORDER BY id DESC
                """)
                rows = c.fetchall()

                if not rows:
                    st.info("还没有发布任务")
                else:
                    for row in rows:
                        tid, title, content, assigned_to, status, study_minutes, feeling, flowers, checkin_time, created_at = row
                        with st.expander(f"#{tid} {title} | {assigned_to} | {status}"):
                            st.write(f"**任务要求：** {content or '无'}")
                            st.caption(f"发布时间：{created_at}")
                            if status == "已打卡":
                                st.success(f"**学习时长：** {study_minutes} 分钟")
                                st.write(f"**学习感悟：** {feeling or '无'}")
                                st.write(f"**获得小红花：** 🌸 {flowers} 朵")
                                st.caption(f"最后打卡时间：{checkin_time}")
                            else:
                                st.warning("成员尚未打卡")

            # ---------- 管理员：成员管理 ----------
            with tab2:
                st.subheader("➕ 手动添加成员（可不用）")
                with st.form("add_member_form", clear_on_submit=True):
                    new_username = st.text_input("成员账号（英文/数字，不要带空格）")
                    new_password = st.text_input("初始密码", type="password")
                    add_submitted = st.form_submit_button("添加成员")

                    if add_submitted:
                        u = new_username.strip()
                        p = new_password.strip()
                        if not u or not p:
                            st.warning("账号和密码不能为空")
                        else:
                            c.execute("SELECT 1 FROM users WHERE username=%s", (u,))
                            exists = c.fetchone()
                            if exists:
                                st.error("这个账号已经存在")
                            else:
                                c.execute(
                                    "INSERT INTO users (username, password, role) VALUES (%s, %s, 'member')",
                                    (u, p)
                                )
                                conn.commit()
                                st.success(f"已添加成员：{u}")
                                st.rerun()

                st.divider()
                st.subheader("🔑 重置成员密码")

                c.execute("SELECT username, role FROM users ORDER BY role, username")
                all_users = c.fetchall()

                if all_users:
                    user_options = [f"{u[0]}（{'管理员' if u[1]=='admin' else '成员'}）" for u in all_users]
                    selected_label = st.selectbox("选择要改密码的账号", user_options)
                    selected_username = all_users[user_options.index(selected_label)][0]

                    reset_pwd = st.text_input("新密码", type="password", key="reset_pwd")
                    if st.button("确认修改密码"):
                        if not reset_pwd.strip():
                            st.warning("新密码不能为空")
                        else:
                            c.execute("UPDATE users SET password=%s WHERE username=%s", (reset_pwd.strip(), selected_username))
                            conn.commit()
                            st.success(f"已修改 {selected_username} 的密码")
                            st.rerun()

                st.divider()
                st.subheader("🗑️ 删除成员")

                c.execute("SELECT username FROM users WHERE role='member' ORDER BY username")
                del_members = [r[0] for r in c.fetchall()]

                if not del_members:
                    st.info("没有可删除的普通成员")
                else:
                    target_del = st.selectbox("选择要删除的成员", del_members)
                    confirm_del = st.checkbox("我确认删除该成员账号（管理员不可删除）")
                    if st.button("删除成员"):
                        if not confirm_del:
                            st.warning("请先勾选确认删除")
                        else:
                            c.execute("DELETE FROM users WHERE username=%s AND role='member'", (target_del,))
                            conn.commit()
                            st.success(f"已删除成员：{target_del}")
                            st.rerun()

                st.divider()
                st.subheader("👥 当前成员列表")

                c.execute("""
                    SELECT u.username, u.role,
                           COALESCE(SUM(CASE WHEN t.status='已打卡' THEN t.flowers ELSE 0 END), 0) AS total_flowers,
                           COUNT(CASE WHEN t.status='已打卡' THEN 1 END) AS done_count
                    FROM users u
                    LEFT JOIN tasks t ON t.assigned_to = u.username
                    GROUP BY u.username, u.role
                    ORDER BY u.role DESC, u.username
                """)
                list_rows = c.fetchall()

                for username, role, total_flowers, done_count in list_rows:
                    role_name = "管理员" if role == "admin" else "成员"
                    st.write(f"- **{username}**（{role_name}）｜已完成 {done_count} 次打卡｜🌸 {total_flowers} 朵")

        else:
            st.subheader(f"{work_user['username']} 的任务")

            c.execute(
                "SELECT COALESCE(SUM(flowers), 0) FROM tasks WHERE assigned_to=%s AND status='已打卡'",
                (work_user["username"],)
            )
            total_flowers = c.fetchone()[0]
            st.info(f"🌺 我的小红花总数：**{total_flowers} 朵**")

            c.execute(
                """
                SELECT id, title, content, status, study_minutes, feeling, flowers, checkin_time, created_at
                FROM tasks WHERE assigned_to=%s ORDER BY id DESC
                """,
                (work_user["username"],)
            )
            rows = c.fetchall()

            if not rows:
                st.info("暂时没有分配给你的任务")
            else:
                for row in rows:
                    tid, title, content, status, study_minutes, feeling, flowers, checkin_time, created_at = row
                    with st.expander(f"#{tid} {title} | {status}"):
                        st.write(f"**任务要求：** {content or '无'}")
                        st.caption(f"发布时间：{created_at}")

                        if status == "已打卡":
                            st.success("**已打卡**")
                            st.write(f"**学习时长：** {study_minutes} 分钟")
                            st.write(f"**学习感悟：** {feeling or '无'}")
                            st.write(f"**获得小红花：** 🌸 {flowers} 朵")
                            st.caption(f"最后打卡时间：{checkin_time}")

                            new_minutes = st.number_input(
                                "修改学习时长（分钟）",
                                min_value=1,
                                max_value=600,
                                value=int(study_minutes or 30),
                                step=5,
                                key=f"edit_minutes_{tid}"
                            )
                            new_feeling = st.text_area(
                                "修改学习感悟",
                                value=feeling or "",
                                key=f"edit_feeling_{tid}"
                            )
                            if st.button("重新提交打卡", key=f"resubmit_btn_{tid}"):
                                if not new_feeling.strip():
                                    st.warning("学习感悟不能为空")
                                else:
                                    new_flowers = calc_flowers(new_minutes)
                                    c.execute(
                                        """
                                        UPDATE tasks
                                        SET study_minutes=%s, feeling=%s, flowers=%s, checkin_time=%s, status='已打卡'
                                        WHERE id=%s
                                        """,
                                        (new_minutes, new_feeling.strip(), new_flowers,
                                         datetime.now().strftime("%Y-%m-%d %H:%M"), tid)
                                    )
                                    conn.commit()
                                    st.success(f"重新提交成功，获得 {new_flowers} 朵小红花")
                                    st.rerun()
                        else:
                            st.caption("打卡规则：完成打卡得 1 朵；≥30分钟再+1；≥60分钟再+2，单次最高3朵🌸")
                            study_minutes_input = st.number_input(
                                "本次学习时长（分钟）",
                                min_value=1,
                                max_value=600,
                                value=30,
                                step=5,
                                key=f"minutes_{tid}"
                            )
                            feeling_input = st.text_area(
                                "学习感悟 / 打卡内容",
                                key=f"feeling_{tid}"
                            )
                            if st.button("✅ 一键打卡", key=f"btn_{tid}"):
                                if not feeling_input.strip():
                                    st.warning("请填写学习感悟")
                                else:
                                    new_flowers = calc_flowers(study_minutes_input)
                                    c.execute(
                                        """
                                        UPDATE tasks
                                        SET status='已打卡', study_minutes=%s, feeling=%s, flowers=%s,
                                            checkin_text=%s, checkin_time=%s
                                        WHERE id=%s
                                        """,
                                        (
                                            study_minutes_input,
                                            feeling_input.strip(),
                                            new_flowers,
                                            feeling_input.strip(),
                                            datetime.now().strftime("%Y-%m-%d %H:%M"),
                                            tid
                                        )
                                    )
                                    conn.commit()
                                    st.success(f"打卡成功，获得 {new_flowers} 朵小红花 🌸")
                                    st.rerun()

        conn.close()


        
    
