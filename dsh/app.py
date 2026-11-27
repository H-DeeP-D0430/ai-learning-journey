# ============================================================
# 诊所医生端 - 极简网页（Streamlit + 本地 Ollama qwen2.5:7b）
# ------------------------------------------------------------
# 最终版：三层防错 + 人情味安抚话术
#
# 整个程序分成五步：
#   1. 配置常量（含 System Prompt）
#   2. 数据库（建表 / 自动补列 / 存 / 读）
#   3. 纯 Python 硬规则拦截（不走大模型，最优先）
#   4. 调用 Ollama + 解析回复 + 后置事实校验（防幻觉）
#   5. 页面布局
#
# 【三层防护，从强到弱】
#   第 1 层 硬规则拦截：头孢+酒这类致命组合，纯 Python 直接拦死，不给 AI 机会
#   第 2 层 后置事实校验：AI 的【现病史】里出现原文没提过的病史词，就黄框提醒
#   第 3 层 提示词约束：Prompt 里写死"不得编造""担忧不算冲突"，降低出错概率
#
# 【重要：怎么清空输入框又不报错】
# Streamlit 有一条硬性规则：只要某个 key 在这一轮里已经渲染成 widget，
# 这一轮就绝对不能再给 st.session_state[key] 赋值，否则会抛出
# StreamlitWidgetAlreadyInstantiatedError。
# 所以清空分"两次运行"完成：
#   第 1 次：点提交 -> 只设置标志 clear_pending = True -> st.rerun()
#   第 2 次：脚本从头跑，在渲染输入框【之前】看到标志，这时赋值完全合法 -> 清空成功
# 还原输入（AI 失败时）用同一招，标志叫 restore_input。
# ============================================================

# requests：用来向 Ollama 发 HTTP 请求
import requests

# sqlite3：Python 自带的小型数据库，不用另外安装
import sqlite3

# re：正则表达式，用来匹配"头孢类药名"这种带变体的关键词
import re

# streamlit：画网页的库，习惯缩写为 st
import streamlit as st


# ============================================================
# 第 1 步：配置常量
# 把网址、模型名、数据库文件名都放这里，以后想改只改这一处
# ============================================================

# Ollama 的 OpenAI 兼容接口地址（注意结尾是 /v1/chat/completions）
OLLAMA_URL = "http://localhost:11434/v1/chat/completions"

# Ollama 本地服务不校验 Key，但 OpenAI 格式要求必须带一个，随便填 ollama 即可
API_KEY = "ollama"

# 使用的模型名，必须是 ollama list 里已经 pull 下来的模型
MODEL_NAME = "qwen2.5:7b"

# 数据库文件名。写相对路径，数据库文件会生成在"启动 streamlit 时所在的文件夹"里
DB_FILE = "clinic.db"

# 两个状态标签。AI 会在输出最顶部原样写其中一个（或不冲突但无法判断时写黄色）
WARN_TAG = "【⚠️ 严重警告：发现用药冲突】"
SAFE_TAG = "【🟢 用药安全】"
UNSURE_TAG = "【🟡 用药需人工复核】"

# 各个段落在页面上的标题名（解析时按这些名字归位）
SEC_ZHUSU = "【主诉】"
SEC_XIANBING = "【现病史】"
SEC_ZHENDUAN = "【初步诊断】"
SEC_YONGYAO = "【用药审查】"
SEC_ANWEI = "【💬 患者安抚话术】"

# System Prompt：告诉 AI 它是什么角色、要按什么格式输出
# 注意：相邻的两个字符串 Python 会自动拼接，中间有 + 变量时前后都必须写 + 号
#
# 【这次重写的三个要点，直接对应之前出现的三种错误】
#   1. 幻觉编造病史（患者没提胃溃疡，AI 自己编出来并报警）
#      -> 明确写死"必须且只能基于用户输入的文本""绝不允许编造或假设病史"
#   2. 把"患者担忧自己得脑瘤"当成药物冲突
#      -> 明确写死"担忧属于主诉症状，绝不构成药物冲突"
#   3. 安抚话术生硬、爱用"我知道您很焦虑"开头
#      -> 改成就事论事、直接给患者吃定心丸，并明令禁止那种废话开头
SYSTEM_PROMPT = (
    # ---------- 角色与铁律 ----------
    "你是一个严谨的临床药师。"
    "审查药物冲突时，必须且只能基于用户输入的文本。"
    "绝不允许编造或假设患者有任何未提及的病史！"
    "如果患者只是表达了某种担忧（如怀疑自己得脑瘤），"
    "这属于主诉症状，绝对不构成药物冲突。"
    "只有明确的药物禁忌（如：头孢+酒，布洛芬+明确提及的胃溃疡）才允许报警。"
    # ---------- 输出结论 ----------
    + "如果发现明确的药物禁忌，必须在输出最顶部写上"
    + WARN_TAG
    + "并解释；若无风险，写"
    + SAFE_TAG
    + "。"
    "绝对禁止自己推荐新药！"
    # ---------- 安抚话术：这一条决定话术是"废话"还是"定心丸" ----------
    # 注意这里的措辞细节：
    #   1. 只给一个"好示例"，不给"坏示例"。
    #      旧版写"不要用'我知道您很焦虑'"，结果模型反而照着这句去模仿。
    #      所以这里用抽象描述"空泛的情绪安慰"，不再出现那句可以被照抄的话。
    #   2. 明确要求"直接说出接下来怎么做"——这才是能吃定心丸的实质内容。
    #   3. 再加一条硬约束：不准提患者情绪、表情，因为输入里根本没有这些信息。
    + "\n\n关于【💬 患者安抚话术】："
    + "请根据患者的客观症状（如疼痛程度、发烧时间），"
    + "生成一句医生能直接对患者说的口语化安抚（限50字）。"
    + "要求：针对他的症状给出现实的宽慰，并直接说出接下来怎么做，让患者安心"
    + "（唯一正确示例：这药能很快缓解您的绞痛，您先躺着休息会儿）。"
    + "禁止任何空泛笼统的情绪安慰开头，不要复述患者的情绪，"
    + "也不要描写患者的脸色或表情——你拿到的只是文字症状记录。"
    + "不要使用医学术语，不要提药名，说话要像医生当面交代那样自然。"
    # ---------- 格式约定 ----------
    + "\n\n请按下面的固定规则输出（这是格式约定，不算推荐新药）："
    + "\n第一行：只能写三选一 —— "
    + WARN_TAG
    + "、"
    + SAFE_TAG
    + "、"
    + UNSURE_TAG
    + "\n然后依次输出四段：【主诉】、【现病史】、【初步诊断】、【用药审查】。"
    + "\n最后输出一段【💬 患者安抚话术】。"
    + "\n每段格式固定为：以【】开头的段名，后面跟一个全角竖线 ｜，再跟内容。"
    + "\n例如：【主诉】｜发热、咳嗽三天。"
    + "\n【主诉】【现病史】【初步诊断】没有提到的写'未提及'，绝不能编造。"
    # 这一条专门针对"AI 自己脑补胃溃疡"：现病史是它最容易犯幻觉的地方
    + "\n【现病史】只能复述患者亲口提到的内容；"
    + "患者没提的既往病史（如胃溃疡、糖尿病、过敏史）一律写'未提及'，"
    + "严禁自行补充，也不要把'患者担心/担心自己得了某病'写成确诊。"
    + "\n不要使用 Markdown 标题符号（#），不要加任何额外说明。"
)


# ============================================================
# 第 2 步：数据库
# ============================================================

# 创建 records 表
# 表已存在时不会重建，旧数据不会丢；旧表缺 prescription 列时下面自动补上
def init_db():
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    # id：自增主键；raw_text：原始口述；prescription：处方药
    # summary：AI 完整输出；created_at：创建时间
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            raw_text TEXT NOT NULL,
            summary TEXT NOT NULL,
            prescription TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        )
        """
    )

    # ---------- 自动补列（兼容旧表） ----------
    # PRAGMA table_info 返回每一列的信息，列名在 row[1]
    cursor.execute("PRAGMA table_info(records)")
    column_names = []
    for row in cursor.fetchall():
        column_names.append(row[1])

    # ALTER TABLE ... ADD COLUMN 只加列、不动数据，比删表重建安全
    if "prescription" not in column_names:
        cursor.execute(
            "ALTER TABLE records ADD COLUMN prescription TEXT NOT NULL DEFAULT ''"
        )

    conn.commit()
    conn.close()


# 保存一条记录
def save_record(raw_text, prescription, summary):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    # 用 ? 占位再传参数，自动处理引号、防止 SQL 注入
    cursor.execute(
        "INSERT INTO records (raw_text, prescription, summary) VALUES (?, ?, ?)",
        (raw_text, prescription, summary),
    )

    conn.commit()
    conn.close()


# 读取全部记录，最新在前
def load_records():
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute(
        "SELECT id, raw_text, prescription, summary, created_at FROM records ORDER BY id DESC"
    )
    rows = cursor.fetchall()

    conn.close()
    return rows


# 防止重复建表：用 session_state 记一个标记，只在第一次运行时建表
if "db_ready" not in st.session_state:
    init_db()
    st.session_state["db_ready"] = True


# ============================================================
# 第 3 步：纯 Python 硬规则拦截（物理拦截，不能全信大模型）
# ------------------------------------------------------------
# 为什么需要这一层？
# 大模型偶尔"变笨"，认不出最经典的配伍禁忌。
# 像 头孢 + 酒精 这种致命组合，必须用确定性代码先拦死，根本不给 AI 机会。
# ============================================================

# 头孢类药名：中文里常见写法是"头孢"开头（头孢氨苄、头孢曲松、头孢克肟…）
# 但不完全等于"头孢"，有些药名写法不同，所以用正则多覆盖几种
CEPHALOSPORIN_PATTERN = re.compile(r"头孢|先锋[0-9一二三四五六七八九十]|ceph|cefal", re.IGNORECASE)

# 酒精相关词。注意"酒"这个字会命中"酒精""喝酒""白酒"
# 但要排除"酒石酸"（一种药物辅料，和喝酒无关）这种误伤
ALCOHOL_PATTERN = re.compile(r"酒(?!石酸)|酒精|乙醇|饮酒|喝酒|喝过酒")

# 其他常见高危组合：每条是一个字典
# 规则：处方里命中 drugs 任意一个 且 症状里命中 conditions 任意一个 -> 拦截
HARD_RULES = [
    {
        "name": "头孢类药物 + 饮酒",
        "drugs": ["头孢", "先锋", "ceph", "cefal"],
        "conditions": ["酒", "酒精", "乙醇", "酗酒"],
        "reason": "头孢类抗生素与酒精同用会引发双硫仑样反应，"
                  "表现为面部潮红、头痛、心悸、呼吸困难，严重可致休克。",
        "advice": "用药期间及停药后 7 天内严禁饮酒，也不能使用含酒精的药品或酒精擦浴。",
    },
    {
        "name": "布洛芬等非甾体抗炎药 + 胃溃疡",
        "drugs": ["布洛芬", "阿司匹林", "双氯芬酸", "萘普生", "塞来昔布", "吲哚美辛"],
        "conditions": ["胃溃疡", "消化道溃疡", "十二指肠溃疡", "胃出血", "消化道出血"],
        "reason": "非甾体抗炎药会损伤胃黏膜，可能诱发溃疡出血或穿孔。",
        "advice": "请由医生更换胃肠安全性更高的方案，如确需使用应同时加用胃黏膜保护剂。",
    },
]


def contains_any(text, keywords):
    """判断 text 里是否包含 keywords 列表中的任何一个词"""
    for word in keywords:
        if word in text:
            return True
    return False


# "担忧/怀疑"类词。患者说"我怀疑自己得了脑瘤""担心是胃溃疡"时，
# 这只是他本人的担心，不是确诊病史，绝不能拿来当用药禁忌的依据。
# 判断方法：检查关键词前面不远处有没有这些词，有就认为"只是担忧，不算病史"。
WORRY_PATTERN = re.compile(r"担心|怀疑|害怕|怕是|会不会|可能|疑似|是不是|以为|恐怕|估计")

# 一个分句的最大长度。超过它就不再往前找"担忧词"，避免跨句误判
CLAUSE_LIMIT = 12


def mention_is_worry_only(text, keyword):
    """
    判断 text 里每次出现 keyword 时，是不是都只是"患者担忧/怀疑"的语境。
    只要有一处是明确的描述（例如"有胃溃疡病史"），就返回 False。
    """
    start = 0
    while True:
        index = text.find(keyword, start)
        if index == -1:
            # 再没有出现过这个关键词了
            break

        # 取关键词前面的那一小段文字，看有没有担忧词
        prefix_start = index - CLAUSE_LIMIT
        if prefix_start < 0:
            prefix_start = 0
        prefix = text[prefix_start:index]

        # 如果这一句里有句号/问号/逗号，只保留最后一个标点之后的部分
        for mark in ["。", "！", "？", "；", "\n", "，", ",", "?", "!"]:
            pos = prefix.rfind(mark)
            if pos != -1:
                prefix = prefix[pos + 1:]

        # 前面没有担忧词 -> 这是明确描述，不是"只是担忧"
        if WORRY_PATTERN.search(prefix) is None:
            return False

        # 继续找下一处
        start = index + len(keyword)

    # 所有出现的地方都在担忧语境里 -> 认为只是担忧
    return True


def hard_rule_check(raw_text, prescription):
    """
    纯 Python 硬规则检查。
    返回一个列表，里面每一条是一个字典：{name, reason, advice}
    列表为空 = 没有命中任何硬规则。
    """
    hits = []

    # 把两段文字都转小写，方便英文药名匹配
    text_lower = raw_text.lower()
    prescription_lower = prescription.lower()

    # ---------- 规则一：头孢 + 酒（用正则，能认出头孢氨苄、头孢曲松等各种变体） ----------
    has_cephalosporin = (CEPHALOSPORIN_PATTERN.search(prescription) is not None) or (
        CEPHALOSPORIN_PATTERN.search(raw_text) is not None
    )
    # 酒精词只看"处方 + 症状"两段，排除"酒石酸"这类误伤
    alcohol_text = raw_text + " " + prescription
    has_alcohol = ALCOHOL_PATTERN.search(alcohol_text) is not None

    if has_cephalosporin and has_alcohol:
        hits.append(
            {
                "name": "头孢类药物 + 饮酒",
                "reason": "头孢类抗生素与酒精同用会引发双硫仑样反应，"
                          "表现为面部潮红、头痛、心悸、呼吸困难，严重可致休克。",
                "advice": "用药期间及停药后 7 天内严禁饮酒，也不能使用含酒精的药品或酒精擦浴。",
            }
        )

    # ---------- 规则二：列表中其它常见高危组合，逐条检查 ----------
    for rule in HARD_RULES:
        # 上面"头孢+酒"已经单独用正则检查过了，这里跳过，避免重复报两次
        if rule["name"] == "头孢类药物 + 饮酒":
            continue

        # 处方里是否出现其中一种药
        hit_drug = False
        for drug in rule["drugs"]:
            if drug.lower() in prescription_lower or drug.lower() in text_lower:
                hit_drug = True
                break

        # 症状里是否出现对应病史
        # 这里要再过滤一层：如果每个条件词都只是"患者担心/怀疑"的语境，
        # 就不算病史，不能报警（例如"我担心自己是胃溃疡"）。
        hit_condition = False
        for condition in rule["conditions"]:
            if condition not in raw_text:
                continue
            # 出现了这个词，而且是明确描述（不是"只是担忧"）
            if not mention_is_worry_only(raw_text, condition):
                hit_condition = True
                break

        if hit_drug and hit_condition:
            hits.append(
                {
                    "name": rule["name"],
                    "reason": rule["reason"],
                    "advice": rule["advice"],
                }
            )

    return hits


# ============================================================
# 第 4 步：调用 Ollama + 解析回复
# ============================================================

# 把处方药整理成一句干净的话，比如 " 阿莫西林，布洛芬 ,, " -> "阿莫西林、布洛芬"
def format_prescription(prescription):
    prescription = prescription.strip()
    if prescription == "":
        return "未填写"

    # 统一中英文逗号，再按逗号切开
    prescription = prescription.replace("，", ",")
    parts = prescription.split(",")

    # 去空格、丢空项
    clean_parts = []
    for part in parts:
        part = part.strip()
        if part != "":
            clean_parts.append(part)

    return "、".join(clean_parts)


def call_ollama(raw_text, prescription):
    """
    把患者口述 + 处方药发给本地 Ollama，返回 AI 生成的文字。
    出错时把错误信息当文字返回（页面能看见原因）。
    """

    headers = {
        "Content-Type": "application/json",
        "Authorization": "Bearer " + API_KEY,  # 注意 Bearer 后面有一个空格
    }

    clean_prescription = format_prescription(prescription)

    # 用户这一头说的话：必须明确带上【患者症状/病史】和【医生处方药】两块
    # 这是上一版容易被忽略的地方 —— 两块内容都要写清楚标签，AI 才不会漏看
    user_content = (
        "【患者症状与病史（患者口述原文）】\n"
        + raw_text.strip()
        + "\n\n【医生开具的处方药】\n"
        + clean_prescription
        + "\n\n请把上面两种信息逐项交叉比对后，严格按格式回答。"
    )

    data = {
        "model": MODEL_NAME,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
        # 0.1 很接近"照实抄"，越低越稳定
        "temperature": 0.1,
    }

    try:
        # timeout=180：升级后输出更长，7B 模型可能要等一会
        response = requests.post(OLLAMA_URL, headers=headers, json=data, timeout=180)

        if response.status_code != 200:
            return "调用失败，状态码：" + str(response.status_code) + "\n" + response.text

        result = response.json()
        content = result["choices"][0]["message"]["content"]
        return content.strip()

    except requests.exceptions.ConnectionError:
        return "无法连接到 Ollama，请确认已经打开 Ollama（命令行执行 ollama serve）。"

    except Exception as error:
        return "发生错误：" + str(error)


# 判断是不是"出错文字"（出错时不存库）
def is_error(summary):
    if summary.startswith("无法连接"):
        return True
    if summary.startswith("发生错误"):
        return True
    if summary.startswith("调用失败"):
        return True
    return False


# 把 AI 输出的某一段文字洗干净：去掉 Markdown 符号、去掉占位符
def clean_value(text):
    """
    处理几种常见的"脏"内容：
      1. 去掉 **加粗**、# 标题、- 列表符号
      2. 如果整段就是 [内容] / 〔内容〕 / <内容> / 内容 这种占位符，返回 ""
         —— 这就是上一版蓝色框里显示"内容"的根因
    """
    text = text.strip()

    # 去掉 Markdown 符号
    text = text.replace("**", "")
    while text.startswith("#"):
        text = text[1:]
    while text.startswith("-"):
        text = text[1:]
    text = text.strip()

    # 去掉一层包裹的方括号 / 圆括号占位符
    placeholders = ["[内容]", "【内容】", "〔内容〕", "<内容>", "（内容）", "(内容)", "内容：", "内容"]
    for placeholder in placeholders:
        if text == placeholder:
            return ""

    return text


# 把 AI 的输出按行拆成 {段名: 内容}
def parse_summary(summary):
    """
    返回字典：
        status   ：最顶部的状态标签
        sections ：{ "【用药审查】": "真实内容", ... }   只放有真实内容的段
        other    ：不符合格式的零碎文字（兜底，保证不丢信息）

    难点：AI 有几种写法，必须都认得：
        A. 【用药审查】｜内容          （约定格式）
        B. 【用药审查】：内容           （冒号）
        C. 【用药审查】内容             （直接接内容）
        D. ### 【用药审查】\n内容       （Markdown 标题 + 下一行内容） <- 上一版就是栽在这
        E. 用药审查：内容               （没有方括号）
    """
    result = {
        "status": "",
        "sections": {},
        "other": [],
    }

    # 段名 -> 下一行内容，用于处理 D 情况
    pending_section = ""

    lines = summary.splitlines()

    for line in lines:
        line = line.strip()

        # Markdown 标题符号先去掉（### 【主诉】）
        while line.startswith("#"):
            line = line[1:]
        line = line.strip()

        # 整行加粗的情况也去掉（**【主诉】**）
        line = line.replace("**", "")
        line = line.strip()

        if line == "":
            continue

        # ---------- 找这一行的"段名" ----------
        section_name = ""
        rest = ""

        if line.startswith("【") and "】" in line:
            end_index = line.find("】")
            section_name = line[0:end_index + 1]
            rest = line[end_index + 1:].strip()
        else:
            # 没有方括号：看看开头是不是某个已知段名（情况 E：用药审查：内容）
            known_names = [
                "主诉", "现病史", "初步诊断", "用药审查", "患者安抚话术",
            ]
            for name in known_names:
                if line.startswith(name):
                    section_name = "【" + name + "】"
                    rest = line[len(name):].strip()
                    break

        # ---------- 不是段名：要么是上一段的内容续行，要么是杂项 ----------
        if section_name == "":
            if pending_section != "":
                # 情况 D：这一段的内容在下一行
                result["sections"][pending_section] = clean_value(line)
                pending_section = ""
            else:
                result["other"].append(line)
            continue

        # ---------- 状态标签 ----------
        if section_name == WARN_TAG or section_name == SAFE_TAG or section_name == UNSURE_TAG:
            result["status"] = section_name
            # 去掉紧跟标签的冒号和全角空格
            while rest.startswith("：") or rest.startswith(":") or rest.startswith("　"):
                rest = rest[1:].strip()
            if rest != "":
                result["sections"][section_name] = clean_value(rest)
            pending_section = ""
            continue

        # ---------- 普通段落 ----------
        # 去掉紧跟的竖线（情况 A）或冒号（情况 B）
        if rest.startswith("｜") or rest.startswith("|"):
            rest = rest[1:].strip()
        while rest.startswith("：") or rest.startswith(":"):
            rest = rest[1:].strip()

        if rest != "":
            # 情况 A / B / C / E：内容和段名在同一行
            result["sections"][section_name] = clean_value(rest)
            pending_section = ""
        else:
            # 情况 D：内容可能在下一行，先记着
            pending_section = section_name

    return result


# 取某一段的内容，取不到就返回"未提及"，并保证不会是占位符
def get_section(parsed, name):
    content = parsed["sections"].get(name, "")
    if content == "":
        return "未提及"
    return content


# ============================================================
# 后置事实校验（防幻觉）
# ------------------------------------------------------------
# 思路很简单：AI 的【现病史】里如果冒出一个"代表性病史词"，
# 但患者的原始口述里压根没出现过，那大概率是模型自己编的。
# 只在页面上给医生提个醒，不拦截、不修改内容。
#
# 词汇表故意挑"一旦出现就很关键"的病名：
#   - 太少   -> 漏检（编了别的病就发现不了）
#   - 太多   -> 容易误报，医生会被无关警告轰炸
# 这里只放常见、且明显影响用药判断的既往病史。
# ============================================================

HISTORY_TERMS = [
    # 消化系统
    "胃溃疡", "十二指肠溃疡", "消化道溃疡", "胃炎", "胃出血", "消化道出血",
    "肝硬化", "肝炎", "胆囊炎", "胰腺炎",
    # 心血管
    "高血压", "冠心病", "心梗", "心肌梗死", "心律失常", "心力衰竭",
    # 内分泌代谢
    "糖尿病", "甲亢", "甲减", "甲状腺功能亢进", "高血脂", "痛风",
    # 呼吸
    "哮喘", "慢阻肺", "肺结核", "肺气肿",
    # 肾脏
    "肾病", "肾炎", "肾衰竭", "尿毒症",
    # 神经
    "癫痫", "脑梗", "脑出血", "中风",
    # 血液 / 免疫 / 其它
    "贫血", "血小板减少", "血友病", "红斑狼疮", "类风湿",
    # 特殊人群
    "怀孕", "孕妇", "妊娠", "哺乳期", "备孕",
    # 过敏（用药安全最相关）
    # 注意这里只放"过敏"两个字，不放"过敏史"。
    # 因为患者可能只说"我对青霉素过敏"，AI 写成"青霉素过敏史"，
    # 用"过敏史"去匹配会误报成幻觉，用"过敏"就刚好覆盖两者。
    "过敏",
]


def check_history_hallucination(summary, raw_text):
    """
    检查 AI 输出里有没有"原文根本没提过"的病史词。
    返回可疑词列表；列表为空说明没发现问题。

    只看 AI 输出中的【现病史】段落 —— 这是模型最容易编造既往病史的地方。
    （如果连【主诉】也一起查，像"患者说担心自己得胃溃疡"这种，
      原文里有'胃溃疡'三个字，反而查不出问题，所以重点放在现病史。）
    """
    parsed = parse_summary(summary)
    xianbing = parsed["sections"].get(SEC_XIANBING, "")

    # 现病史没写或本来就写了"未提及"，没什么可查的
    if xianbing == "" or xianbing == "未提及":
        return []

    unverified = []
    for term in HISTORY_TERMS:
        # AI 的现病史里出现了这个词
        if term in xianbing:
            # 但患者的原始口述里没有出现过 -> 可疑
            if term not in raw_text:
                unverified.append(term)

    return unverified


# ============================================================
# 第 5 步：页面部分
# ============================================================

st.set_page_config(page_title="诊所医生端", page_icon="🩺", layout="wide")
st.title("🩺 诊所医生端")
st.caption("输入患者口述与处方药，一键生成病历并完成用药审查，自动保存到本地数据库")


# ------------------------------------------------------------
# 把"处理一次问诊"的完整流程封装成一个函数。
# 这样做的好处：表单提交前后，session_state 的读写都集中在能看清楚的地方。
# ------------------------------------------------------------
def process_visit(raw_text, prescription):
    """
    处理一次问诊：硬规则拦截 -> 调 AI -> 解析 -> 显示 -> 存库。
    返回 True  = 处理正常结束（成功拿到结果，或命中硬规则被拦截），可以清空输入框
    返回 False = 没有真正处理（空输入 / AI 调用失败），输入框应保留原内容
    """

    # 空输入保护
    if raw_text.strip() == "":
        st.warning("请先输入患者口述内容。")
        return False

    # 先把这次输入原样备份一份。
    # 万一 AI 调用失败，就用这份备份把内容还回输入框，免得医生重新打一遍。
    # 备份存的是普通变量（不是 widget 的 key），所以可以随便读写。
    st.session_state["last_input"] = {
        "raw_text": raw_text,
        "prescription": prescription,
    }

    # ================================================
    # 第一步：纯 Python 硬规则拦截（在调用 AI 之前！）
    # ================================================
    hard_hits = hard_rule_check(raw_text, prescription)

    if len(hard_hits) > 0:
        # ---------- 命中硬规则：巨大红色警告，直接阻断 AI 调用 ----------
        st.error(
            "🚨 **物理拦截：发现高危用药冲突，已阻断 AI 分析** 🚨\n\n"
            "系统检测到以下必须立即处理的风险，本次不会调用大模型。"
        )

        for hit in hard_hits:
            # 每个命中项单独一个红框，标题 + 原因 + 处理建议
            st.error(
                "**⚠️ " + hit["name"] + "**\n\n"
                + "**风险说明：**" + hit["reason"] + "\n\n"
                + "**处理建议：**" + hit["advice"]
            )

        # 把原始信息也展示出来，方便医生核对
        st.write("**处方药：**" + format_prescription(prescription))
        st.write("**患者口述：**" + raw_text.strip())

        # 保存一条"拦截记录"到数据库，方便事后追责和复盘
        block_summary = "【⚠️ 严重警告：发现用药冲突】（纯 Python 硬规则拦截，未调用 AI）\n"
        for hit in hard_hits:
            block_summary = (
                block_summary
                + "【" + hit["name"] + "】｜" + hit["reason"] + "\n"
            )
        save_record(raw_text, prescription.strip(), block_summary)
        st.info("已把这次拦截记录保存到数据库（历史记录里可查），便于复盘。")

        # 把这次拦截也记成"本次处理结果"，页面下方能回看
        st.session_state["last_result"] = block_summary
        # 拦截时没有 AI 输出，自然也不该残留上一次的幻觉提示
        st.session_state["last_unverified"] = []
        # 拦截时的专门提示（会显示在"本次处理结果"区域，rerun 之后仍然可见）
        st.session_state["last_notice"] = "🚨 本次已被硬规则拦截并停止 AI 分析，输入框已清空。请先处理用药风险。"
        # 拦截属于"处理完毕"，返回 True，让表单清空
        return True

    # ================================================
    # 第二步：硬规则没命中，交给 AI 继续审查
    # ================================================
    with st.spinner("正在调用本地模型生成病历并审查用药，请稍候……"):
        summary = call_ollama(raw_text, prescription)

    if is_error(summary):
        st.error(summary)
        st.warning("本次结果没有保存。输入内容已自动还原，检查 Ollama 服务后可直接重试。")
        st.session_state["last_result"] = summary
        # 调用失败没有 AI 输出，清掉上一次的幻觉提示，避免张冠李戴
        st.session_state["last_unverified"] = []
        # 返回 False：调用方会把 restore_input 置为 True，下一页把输入还原
        return False

    parsed = parse_summary(summary)

    st.markdown("### AI 生成病历")

    # ---------- 后置事实校验（防幻觉） ----------
    # 位置很关键：放在最上面，医生一眼就能看到，不会先被下面的病历带偏。
    # 提醒而不拦截：内容照常展示、照常存库，只是让医生多看一眼。
    #
    # 【注意】这里算出来的结果要同时存进 session_state。
    # 因为提交后会执行 st.rerun()，本轮的 st.warning 会被清掉；
    # 只有存进 session_state，才能在"本次处理结果"区域持续显示给医生看。
    unverified = check_history_hallucination(summary, raw_text)
    st.session_state["last_unverified"] = unverified

    if len(unverified) > 0:
        st.warning(
            "⚠️ AI 生成内容可能包含原文未提及的病史，请医生仔细核对！\n\n"
            "**可疑词汇（原文中找不到）：**" + "、".join(unverified)
        )

    # ---------- 顶部状态：红框警告 / 绿框安全 ----------
    if parsed["status"] == WARN_TAG:
        reason = parsed["sections"].get(WARN_TAG, "")
        if reason == "":
            st.error(WARN_TAG)
        else:
            st.error(WARN_TAG + "\n\n" + reason)

    elif parsed["status"] == SAFE_TAG:
        reason = parsed["sections"].get(SAFE_TAG, "")
        if reason == "":
            st.success(SAFE_TAG)
        else:
            st.success(SAFE_TAG + "\n\n" + reason)

    else:
        st.warning("⚠️ 模型未给出明确的用药审查结论，请人工复核以下内容。")

    # ---------- 病历三段 ----------
    st.markdown("**【主诉】**　" + get_section(parsed, SEC_ZHUSU))
    st.markdown("**【现病史】**　" + get_section(parsed, SEC_XIANBING))
    st.markdown("**【初步诊断】**　" + get_section(parsed, SEC_ZHENDUAN))

    # ---------- 用药审查正文：直接展示 AI 的真实内容 ----------
    review = get_section(parsed, SEC_YONGYAO)
    st.markdown("**【用药审查】**")
    if review == "未提及":
        st.warning("模型没有按规定返回用药审查内容，请人工复核。")
        with st.expander("查看模型原始输出"):
            st.code(summary)
    else:
        st.markdown(review)

    # ---------- 安抚话术：绿框 ----------
    comfort = get_section(parsed, SEC_ANWEI)
    st.markdown("**【💬 患者安抚话术】**")
    if comfort == "未提及":
        st.warning("模型没有返回安抚话术，请人工补充。")
    else:
        st.success(comfort)

    # ---------- 兜底：不符合格式的零碎内容 ----------
    if len(parsed["other"]) > 0:
        with st.expander("模型返回的其他内容"):
            st.markdown("\n".join(parsed["other"]))

    # ---------- 存库 ----------
    save_record(raw_text, prescription.strip(), summary)
    st.success("已保存到数据库。")

    # 记成"本次处理结果"，页面下方能回看完整原文
    st.session_state["last_result"] = summary
    st.session_state["last_notice"] = ""
    return True


# ---------- 显示上一次的处理结果（表单提交后页面会重跑，结果存在 session_state 里） ----------
if "last_result" in st.session_state:
    last = st.session_state["last_result"]
    st.divider()
    st.markdown("### 本次处理结果")

    # 上次处理完的简短结论，存在普通变量里，rerun 之后依然能看到
    if st.session_state.get("last_notice", "") != "":
        st.success(st.session_state["last_notice"])

    # 【防幻觉校验结果】也在这里再显示一次。
    # 因为 rerun 会把处理当轮的 st.warning 冲掉，不在这里复显医生就看不到了。
    last_unverified = st.session_state.get("last_unverified", [])
    if len(last_unverified) > 0:
        st.warning(
            "⚠️ AI 生成内容可能包含原文未提及的病史，请医生仔细核对！\n\n"
            "**可疑词汇（原文中找不到）：**" + "、".join(last_unverified)
        )

    if is_error(last):
        st.error(last)
    else:
        last_parsed = parse_summary(last)
        if last_parsed["status"] == WARN_TAG:
            st.error(WARN_TAG)
        elif last_parsed["status"] == SAFE_TAG:
            st.success(SAFE_TAG)
        elif last_parsed["status"] == UNSURE_TAG:
            st.warning(UNSURE_TAG)
        with st.expander("查看完整内容", expanded=True):
            st.markdown(last)

# ------------------------------------------------------------
# 输入表单
# ------------------------------------------------------------
# st.form 的作用：把几个输入框 + 按钮打包成一个"表单块"。
# - 用户在表单里打字时，页面不会每敲一个字就重跑一次，速度快很多
# - 点"生成病历"时才提交，提交后代码才会执行下面的 if submitted 分支
#
# 【怎么做到清空输入框而且不报 StreamlitWidgetAlreadyInstantiatedError】
# 那个报错的触发条件是：某个 widget 已经在【本次运行】中渲染过，
# 之后脚本又去给它同名的 session_state 赋值。
# 所以绝对不能写成：
#     submitted = st.form_submit_button(...)   # 表单和输入框已经渲染
#     if submitted:
#         st.session_state["f_raw"] = ""       # ← 这里就会炸
#
# 正确做法是"分两步、跨两次运行"：
#   第 1 次运行：用户点提交 -> 只设置一个标志 clear_pending = True，然后 st.rerun()
#                （st.rerun 会立刻结束本次运行，后面不会再碰任何输入框的 key）
#   第 2 次运行：脚本从头开始跑，在渲染表单【之前】看到 clear_pending，
#                这时输入框还没被创建，随便赋值都合法 -> 清空成功 -> 再清掉标志
# 还原输入也是同一招，只是标志换成 restore_input。

FORM_KEY = "visit_form_v1"

# ---------- 渲染表单之前：处理上次留下的"清空 / 还原"请求 ----------
# 这些赋值都发生在 st.text_area / st.text_input 调用之前，所以完全合法。

# 第一次运行：两个 key 还不存在，先初始化成空字符串
if "f_raw" not in st.session_state:
    st.session_state["f_raw"] = ""
if "f_presc" not in st.session_state:
    st.session_state["f_presc"] = ""

# 上一次处理成功 -> 现在（重新运行且尚未渲染）把输入框清空
if st.session_state.get("clear_pending", False):
    st.session_state["f_raw"] = ""
    st.session_state["f_presc"] = ""
    st.session_state["clear_pending"] = False

# 上一次 AI 调用失败 -> 把备份的内容还回输入框，方便医生直接重试
if st.session_state.get("restore_input", False):
    saved_input = st.session_state.get("last_input", {})
    st.session_state["f_raw"] = saved_input.get("raw_text", "")
    st.session_state["f_presc"] = saved_input.get("prescription", "")
    st.session_state["restore_input"] = False

with st.form(FORM_KEY, clear_on_submit=False, border=False):

    raw_text = st.text_area(
        "患者问诊口述记录",
        key="f_raw",
        height=200,
        placeholder="例如：患者男，35 岁，从三天前开始喉咙痛、发烧，最高 38.5 度，偶尔咳嗽，没有痰……",
    )

    prescription = st.text_input(
        "医生开具的处方药（请用逗号隔开，如：阿莫西林, 布洛芬）",
        key="f_presc",
        placeholder="阿莫西林, 布洛芬",
    )

    # 表单里必须用 form_submit_button，不能用普通的 st.button
    submitted = st.form_submit_button("生成病历", type="primary")

# 只有点了"生成病历"才进来；没点就是 False
if submitted:
    # process_visit 返回 True = 正常处理完毕（含硬规则拦截），False = 空输入或 AI 调用失败
    ok = process_visit(raw_text, prescription)

    # 注意：这里【只改标志位】，绝对不改 f_raw / f_presc 这两个输入框的 key
    if ok:
        st.session_state["clear_pending"] = True
        # 如果 process_visit 已经写过专门的提示（比如硬规则拦截），就沿用它的
        if st.session_state.get("last_notice", "") == "":
            st.session_state["last_notice"] = "处理完成，记录已保存到数据库，输入框已清空，可以录入下一位患者。"
    else:
        st.session_state["restore_input"] = True
        st.session_state["last_notice"] = ""

    # 立刻重新运行页面：下一次运行会在渲染表单前处理上面的标志
    st.rerun()

# ---------- 历史记录 ----------
st.divider()
st.markdown("### 历史记录")

records = load_records()

if len(records) == 0:
    st.info("暂无历史记录。")

else:
    for row in records:
        # 0=id，1=raw_text，2=prescription，3=summary，4=created_at
        record_id = row[0]
        old_raw_text = row[1]
        old_prescription = row[2]
        old_summary = row[3]
        created_at = row[4]

        if old_prescription is None or old_prescription == "":
            old_prescription = "（未填写）"

        title = "#" + str(record_id) + "　" + created_at + "　💊 " + old_prescription

        with st.expander(title):
            col_left, col_right = st.columns(2)

            with col_left:
                st.markdown("**原始口述**")
                st.write(old_raw_text)
                st.markdown("**处方药**")
                st.write(old_prescription)

            with col_right:
                st.markdown("**生成病历与用药审查**")
                st.markdown(old_summary)
