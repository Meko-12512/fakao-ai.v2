import json
import os
from datetime import datetime

import psycopg2
import streamlit as st
from openai import OpenAI
from pypdf import PdfReader

st.set_page_config(page_title="AI法考助手", page_icon="⚖️", layout="wide")

# ================== 配置 ==================
TEAM_INVITE_CODE = "fakao2026"

try:
    api_key = st.secrets["DEEPSEEK_API_KEY"]
except Exception:
    api_key = os.getenv("DEEPSEEK_API_KEY", "")

try:
    DATABASE_URL = st.secrets["DATABASE_URL"]
except Exception:
    DATABASE_URL = os.getenv("DATABASE_URL", "")

client = None
if api_key:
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

# ================== Neon PostgreSQL ==================
def get_conn():
    if not DATABASE_URL:
        st.error("没有配置 DATABASE_URL，请在 Streamlit Cloud Secrets 或本地 secrets.toml 添加 Neon 连接串。")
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

    c.execute(
        "INSERT INTO users (username, password, role) VALUES (%s, %s, %s) ON CONFLICT (username) DO NOTHING",
        ("admin", "admin123", "admin")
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

# ================== 登录状态 ==================
if "work_user" not in st.session_state:
    st.session_state.work_user = None

# ================== 侧边栏 ==================
with st.sidebar:
    st.title("法考学习系统")

    if st.session_state.work_user is not None:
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

        if st.button("退出登录", key="logout_btn"):
            st.session_state.work_user = None
            st.rerun()

        st.divider()
        # 默认先显示团队工作台，避免成员找不到打卡
        page = st.radio(
            "功能导航",
            ["🗂️ 团队工作台", "⚖️ AI法考助手"],
            key=f"nav_{uinfo['username']}"
        )
    else:
        st.info("请先登录使用")
        page = None

# ================== 未登录：只显示登录 / 注册 ==================
if st.session_state.work_user is None:
    st.title("⚖️ AI法考助手 & 🗂️ 团队工作台")
    st.caption("内部系统，请使用团队账号登录")

    auth_mode = st.radio(
        "请选择操作",
        ["🔐 登录", "📝 新成员注册"],
        horizontal=True,
        key="auth_mode"
    )

    if auth_mode == "🔐 登录":
        st.subheader("请登录")
        username = st.text_input("账号", key="login_username")
        password = st.text_input("密码", type="password", key="login_password")

        if st.button("登录", key="login_btn"):
            conn = get_conn()
            c = conn.cursor()
            c.execute(
                "SELECT username, role FROM users WHERE username=%s AND password=%s",
                (username.strip(), password.strip())
            )
            row = c.fetchone()
            conn.close()

            if row:
                st.session_state.work_user = {"username": row[0], "role": row[1]}
                st.rerun()
            else:
                st.error("账号或密码错误")

    else:
        st.subheader("新成员注册")
        st.caption(f"注册需要团队邀请码（当前默认：{TEAM_INVITE_CODE}）")

        reg_username = st.text_input("设置账号（英文/数字，不要空格）", key="reg_username")
        reg_password = st.text_input("设置密码", type="password", key="reg_password")
        reg_password2 = st.text_input("确认密码", type="password", key="reg_password2")
        reg_code = st.text_input("团队邀请码", key="reg_code")

        if st.button("注册账号", key="reg_btn"):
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
                    st.success("注册成功，请切到『登录』标签页登录")

    st.stop()

# ================== 已登录 ==================
work_user = st.session_state.work_user
username = work_user["username"]
role = work_user["role"]

# ================== 页面1：团队工作台 ==================
if page == "🗂️ 团队工作台":
    st.title("🗂️ 团队工作台")

    conn = get_conn()
    c = conn.cursor()

    if role == "admin":
        admin_menu = st.radio(
            "管理菜单",
            ["📋 任务管理", "👥 成员管理"],
            horizontal=True,
            key="admin_menu"
        )

        if admin_menu == "📋 任务管理":
            st.subheader("📤 布置任务")

            c.execute("SELECT username FROM users WHERE role='member' ORDER BY username")
            members = [r[0] for r in c.fetchall()]

            if not members:
                st.warning("当前还没有普通成员，请让成员自己注册，或在『成员管理』添加。")
            else:
                assigned_to = st.selectbox("分配给成员", members)
                title = st.text_input("任务标题")
                content = st.text_area("任务要求/说明")

                if st.button("📤 发布任务", type="primary"):
                    if not title.strip():
                        st.warning("任务标题不能为空")
                    else:
                        c.execute(
                            "INSERT INTO tasks (title, content, assigned_to, status, created_at) VALUES (%s, %s, %s, %s, %s)",
                            (title, content, assigned_to, "待打卡", datetime.now().strftime("%Y-%m-%d %H:%M"))
                        )
                        conn.commit()
                        conn.close()
                        st.success("任务已发布")
                        st.rerun()

            st.divider()
            st.subheader("🌸 成员小红花统计")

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
                for u, total_flowers, done_count in flower_rows:
                    st.write(f"🌸 **{u}**：共获得 **{total_flowers} 朵小红花**（已完成 {done_count} 次打卡）")

            st.divider()
            st.subheader("📋 所有任务与打卡情况")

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
                    st.markdown(f"### #{tid} {title}")
                    st.write(f"**分配给：** {assigned_to} ｜ **状态：** {status}")
                    st.write(f"**任务要求：** {content or '无'}")
                    st.caption(f"发布时间：{created_at}")

                    if status == "已打卡":
                        st.success(f"**学习时长：** {study_minutes} 分钟 ｜ **小红花：** 🌸 {flowers} 朵")
                        st.write(f"**学习感悟：** {feeling or '无'}")
                        st.caption(f"最后打卡时间：{checkin_time}")
                    else:
                        st.warning("成员尚未打卡")
                    st.divider()

        else:
            st.subheader("➕ 手动添加成员（可不用，成员也能自己注册）")
            new_username = st.text_input("成员账号（英文/数字，不要带空格）")
            new_password = st.text_input("初始密码", type="password")

            if st.button("➕ 添加成员"):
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
                        conn.close()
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
                        c.execute(
                            "UPDATE users SET password=%s WHERE username=%s",
                            (reset_pwd.strip(), selected_username)
                        )
                        conn.commit()
                        conn.close()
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
                        conn.close()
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

            for u, r, total_flowers, done_count in list_rows:
                role_name = "管理员" if r == "admin" else "成员"
                st.write(f"- **{u}**（{role_name}）｜已完成 {done_count} 次打卡｜🌸 {total_flowers} 朵")

    else:
        # ---------- 成员页面 ----------
        st.subheader(f"{username} 的学习任务")

        c.execute(
            "SELECT COALESCE(SUM(flowers), 0) FROM tasks WHERE assigned_to=%s AND status='已打卡'",
            (username,)
        )
        total_flowers = c.fetchone()[0]
        st.success(f"🌺 我的小红花总数：**{total_flowers} 朵**")
        st.caption("打卡规则：完成打卡得 1 朵；≥30分钟再+1；≥60分钟再+2，单次最高 3 朵 🌸")

        c.execute("""
            SELECT id, title, content, status, study_minutes, feeling, flowers, checkin_time, created_at
            FROM tasks WHERE assigned_to=%s ORDER BY id DESC
        """, (username,))
        rows = c.fetchall()

        if not rows:
            st.info("暂时没有分配给你的任务")
        else:
            for row in rows:
                tid, title, content, status, study_minutes, feeling, flowers, checkin_time, created_at = row
                st.markdown(f"### #{tid} {title}（{status}）")
                st.write(f"**任务要求：** {content or '无'}")
                st.caption(f"发布时间：{created_at}")

                if status == "已打卡":
                    st.success(f"已打卡 ｜ 学习时长：{study_minutes} 分钟 ｜ 🌸 {flowers} 朵小红花")
                    st.write(f"**学习感悟：** {feeling or '无'}")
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
                            c.execute("""
                                UPDATE tasks
                                SET study_minutes=%s, feeling=%s, checkin_text=%s,
                                    flowers=%s, checkin_time=%s, status='已打卡'
                                WHERE id=%s
                            """, (
                                new_minutes, new_feeling.strip(), new_feeling.strip(),
                                new_flowers, datetime.now().strftime("%Y-%m-%d %H:%M"), tid
                            ))
                            conn.commit()
                            conn.close()
                            st.success(f"重新提交成功，获得 {new_flowers} 朵小红花")
                            st.rerun()
                else:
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
                    if st.button("✅ 一键打卡", type="primary", key=f"btn_{tid}"):
                        if not feeling_input.strip():
                            st.warning("请填写学习感悟")
                        else:
                            new_flowers = calc_flowers(study_minutes_input)
                            c.execute("""
                                UPDATE tasks
                                SET status='已打卡', study_minutes=%s, feeling=%s,
                                    checkin_text=%s, flowers=%s, checkin_time=%s
                                WHERE id=%s
                            """, (
                                study_minutes_input, feeling_input.strip(), feeling_input.strip(),
                                new_flowers, datetime.now().strftime("%Y-%m-%d %H:%M"), tid
                            ))
                            conn.commit()
                            conn.close()
                            st.success(f"打卡成功，获得 {new_flowers} 朵小红花 🌸")
                            st.rerun()

                st.divider()

    conn.close()

# ================== 页面2：AI法考助手 ==================
else:
    st.title("我的法考 AI 辅导助手")

    if client is None:
        st.error("未配置 DEEPSEEK_API_KEY，请在 Secrets 里添加后再使用 AI 功能。")
        st.stop()

    HISTORY_FILE = f"chat_history_{username}.json"
    KB_FILE = f"kb_{username}.json"
    messages_key = f"messages_{username}"
    kb_key = f"kb_{username}"
    processed_key = f"processed_files_{username}"

    if messages_key not in st.session_state:
        saved = load_json(HISTORY_FILE, [])
        if saved and isinstance(saved, list):
            st.session_state[messages_key] = saved
            st.session_state[messages_key][0] = {"role": "system", "content": SYSTEM_PROMPT}
        else:
            st.session_state[messages_key] = [{"role": "system", "content": SYSTEM_PROMPT}]

    if kb_key not in st.session_state:
        st.session_state[kb_key] = load_json(KB_FILE, [])

    if processed_key not in st.session_state:
        st.session_state[processed_key] = []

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
                if file_key in st.session_state[processed_key]:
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
                        st.session_state[kb_key].append({
                            "source": uploaded_file.name,
                            "text": chunk
                        })
                    st.session_state[processed_key].append(file_key)
                    changed = True
                    st.success(f"已加入知识库：{uploaded_file.name}（{len(chunks)} 段）")

            if changed:
                save_json(KB_FILE, st.session_state[kb_key])

        source_count = len(set(item.get("source", "") for item in st.session_state[kb_key]))
        st.caption(f"我的知识库：{source_count} 个文件，共 {len(st.session_state[kb_key])} 个片段")

        if st.button("清空我的对话", key="clear_chat_btn"):
            st.session_state[messages_key] = [{"role": "system", "content": SYSTEM_PROMPT}]
            save_json(HISTORY_FILE, st.session_state[messages_key])
            st.rerun()

        if st.button("清空我的知识库", key="clear_kb_btn"):
            st.session_state[kb_key] = []
            st.session_state[processed_key] = []
            save_json(KB_FILE, [])
            st.rerun()

    for msg in st.session_state[messages_key]:
        if msg["role"] != "system":
            with st.chat_message(msg["role"]):
                st.write(msg["content"])

    question = st.chat_input("请输入你的法考问题...")

    if question:
        st.session_state[messages_key].append({"role": "user", "content": question})
        save_json(HISTORY_FILE, st.session_state[messages_key])
        with st.chat_message("user"):
            st.write(question)

        mode_prompts = {
            "自由问答": "",
            "出选择题": "请针对我提到的知识点出一道法考选择题，给出 A/B/C/D 选项。先不要公布答案和解析，等我回答后再讲解。",
            "批改主观题": "请按法考主观题采分点批改我的回答，指出漏掉的结论、法条依据和案情分析，并给出规范答题示范。",
            "总结易错点": "请总结这个知识点的法考常见易错点、易混淆点和记忆口诀。"
        }

        extra = mode_prompts[mode]

        matched = search_kb(question, st.session_state[kb_key], top_k=4)
        if matched:
            refs = "\n\n".join(
                f"【来源：{item['source']}】\n{item['text']}" for item in matched
            )
            extra += "\n\n以下是知识库中检索到的参考资料，请优先结合资料回答，并注明参考来源：\n" + refs

        send_messages = st.session_state[messages_key].copy()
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

        st.session_state[messages_key].append({"role": "assistant", "content": answer})
        save_json(HISTORY_FILE, st.session_state[messages_key])
