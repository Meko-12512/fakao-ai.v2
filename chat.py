import json
import os
import streamlit as st
from openai import OpenAI
from pypdf import PdfReader

st.title("我的法考AI辅导助手")

client = OpenAI(
    api_key=st.secrets["DEEPSEEK_API_KEY"],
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
    # 简单关键词匹配：提取中文单字/双字和英文数字词
    terms = set()
    q = query.strip()
    for i in range(len(q)):
        terms.add(q[i])
        if i + 1 < len(q):
            terms.add(q[i:i+2])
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

# 1. 加载上次保存的聊天记录
if "messages" not in st.session_state:
    saved = load_json(HISTORY_FILE, [])
    if saved and isinstance(saved, list):
        st.session_state.messages = saved
        st.session_state.messages[0] = {"role": "system", "content": SYSTEM_PROMPT}
    else:
        st.session_state.messages = [{"role": "system", "content": SYSTEM_PROMPT}]

# 2. 加载本地知识库
if "kb" not in st.session_state:
    st.session_state.kb = load_json(KB_FILE, [])

if "processed_files" not in st.session_state:
    st.session_state.processed_files = []

# 左边栏
with st.sidebar:
    st.header("设置")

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
                text = "\n".join([(page.extract_text() or "") for page in reader.pages])
            else:
                text = uploaded_file.read().decode("utf-8", errors="ignore")

            if len(text.strip()) < 10:
                st.warning(f"{uploaded_file.name} 没读出文字，可能是扫描版图片PDF。")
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

    # 显示知识库统计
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

# 显示历史消息（跳过 system）
for msg in st.session_state.messages:
    if msg["role"] != "system":
        with st.chat_message(msg["role"]):
            st.write(msg["content"])

question = st.chat_input("请输入你的问题...")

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

    # 检索知识库相关片段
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



        
    
