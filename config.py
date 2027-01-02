"""全局配置：分辨率、颜色表、HUD 遮挡区、可调参数。"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROFILE_DIR = ROOT / "profile"
SCREENSHOT_DIR = ROOT / "screenshots"
DEBUG_DIR = ROOT / "debug"
LOG_DIR = ROOT / "logs"
for _d in (SCREENSHOT_DIR, DEBUG_DIR, LOG_DIR):
    _d.mkdir(exist_ok=True)

# ---------- 域名（--domain 可切换；不同域名登录的账号互不相通 → 可并行多开） ----------
DOMAIN = "zorr.pro"
SUFFIX = ""          # 非默认域名时给状态文件名加后缀（loadout_state_xxx.json / gear_progress_xxx.json）


def use_domain(domain: str):
    """切换游戏域名。非默认域名自动用一套独立的运行目录（profile_xxx / logs_xxx / debug_xxx），
    这样不同域名的机器人可以同时开，不会抢同一个浏览器 profile / 日志 / 调试图。"""
    global DOMAIN, SUFFIX, PROFILE_DIR, LOG_DIR, DEBUG_DIR
    d = (domain or "").strip().lower()
    for p in ("https://", "http://"):
        if d.startswith(p):
            d = d[len(p):]
    d = d.strip("/") or "zorr.pro"
    DOMAIN = d
    if d == "zorr.pro":
        SUFFIX = ""
        PROFILE_DIR = ROOT / "profile"
        DEBUG_DIR = ROOT / "debug"
        LOG_DIR = ROOT / "logs"
    else:
        SUFFIX = "_" + d.replace(".", "_")
        PROFILE_DIR = ROOT / ("profile" + SUFFIX)
        DEBUG_DIR = ROOT / ("debug" + SUFFIX)
        LOG_DIR = ROOT / ("logs" + SUFFIX)
        LOG_DIR.mkdir(exist_ok=True)
        DEBUG_DIR.mkdir(exist_ok=True)

# ---------- 画面 ----------
W, H = 1280, 800
CX, CY = W // 2, H // 2

# ---------- 地图（v1.2：只打 Jungle） ----------
MAP = "Jungle"       # 启动时在主菜单点选的地图标签（Plains / Desert / Ocean / Jungle / Arctic / ...）；空字符串 = 不切图，沿用 profile 上次选的
# 各地图地表配色（视觉用）：bg=地表底色（HUD 遮挡区涂它）；wall/wall_tol=墙体颜色掩码（"flat"=±tol 匹配）；"jungle"=绿色墙体专用判定（见 vision._wall_mask）
MAP_PALETTE = {
    "plains": {"bg": (28, 164, 100), "wall": (108, 68, 44), "wall_tol": 40, "wall_rule": "flat"},
    # Jungle 实测（2026-12-31 headless 截图）：地表主色 ≈ RGB(57,160,71)（另有一片偏亮的 (50,168,82) 草地、零散深一点的小圆点），
    # 墙 = 深绿色细藤条 ≈ RGB(41,134,64)。墙和地表只差 ~25 个 G 值，固定 ±tol 分不开 → 用专用规则
    "jungle": {"bg": (57, 160, 71), "wall": (41, 134, 64), "wall_tol": 0, "wall_rule": "jungle"},
}

# ---------- 颜色（RGB） ----------
BG = (28, 164, 100)          # 草地底色 #1ca464（use_map 会按地图改写）
WALL = (108, 68, 44)         # 墙体 #6c442c
WALL_TOL = 40                # 墙体判定容差（wall_rule="flat" 时用）
WALL_RULE = "flat"           # "flat"=±tol 匹配 WALL；"jungle"=Jungle 深绿藤条判定


def use_map(name: str) -> bool:
    """切换地图：设置 MAP，并把视觉配色（BG / WALL / WALL_TOL / WALL_RULE）换成该地图的。
    没适配过的地图返回 False，配色退回 Plains。"""
    global MAP, BG, WALL, WALL_TOL, WALL_RULE
    MAP = (name or "").strip()
    pal = MAP_PALETTE.get(MAP.lower())
    ok = pal is not None
    pal = pal or MAP_PALETTE["plains"]
    BG, WALL, WALL_TOL, WALL_RULE = pal["bg"], pal["wall"], pal["wall_tol"], pal["wall_rule"]
    return ok


use_map(MAP)

PLAYER_HP = (252, 156, 188)  # 自己血条粉色 #fc9cbc
BAR_LIME = (132, 228, 60)    # 怪物血条填充（受损时）#84e43c
BAR_WHITE = (252, 252, 252)  # 怪物血条（满血时白）
DROP_GREEN = (92, 236, 92)   # 掉落气泡（Common）#5cec5c

# 稀有度文字颜色（沿用 florr.io 配色，Common/Unusual 已实测一致）
RARITY_COLORS = {
    "Common": (126, 239, 109),
    "Unusual": (255, 230, 93),
    "Rare": (77, 82, 227),
    "Epic": (134, 31, 222),
    "Legendary": (222, 31, 31),
    "Mythic": (31, 219, 222),
    "Ultra": (255, 43, 117),
    "Super": (43, 255, 163),
    # "Omega": 未实测，不纳入（避免与 Unusual 金色混淆）
}

# HUD 遮挡区 (x0, y0, x1, y1)：检测前用背景色填充
HUD_RECTS = [
    (0, 0, 520, 100),        # 顶部按钮行
    (0, 100, 280, 400),      # 左上 队伍列表
    (1070, 0, 1280, 115),    # 右上 统计 + 小地图
    (0, 480, 75, 800),       # 左下按钮列
    (60, 650, 430, 800),     # 聊天
    (410, 640, 870, 800),    # 底部花瓣栏
]

# ---------- 行为参数 ----------
# 稀有度阶梯（用于「装配了 N 个高一级花瓣 → 下一级不再是危险源」的威胁豁免）
RARITY_ORDER = ["Common", "Unusual", "Rare", "Epic", "Legendary", "Mythic", "Ultra", "Super", "Omega"]
# 旧豁免阶梯（没有凑满 HIGH_EQUIP_NEED 个同稀有度花瓣时生效）：
#   装 1 个 Unusual → 不把 Unusual 当危险；装 3 个 >=Unusual → 不把 Rare 当危险；依此类推
SAFE_NEED_FIRST = 1          # 第 1 级（Unusual）只需 1 个
SAFE_NEED_NEXT = 3           # 之后每一级需要 3 个不低于上一级的花瓣
# 新分档规则（2026-12-24）：装配了 ≥HIGH_EQUIP_NEED 个同稀有度 a 的花瓣 →
#   忽略 rank ≤ a-1 的怪；可打 rank==a 的怪，优先打 rank==a+1 的怪；逃离 rank ≥ a+2 的怪
HIGH_EQUIP_NEED = 5
# v1.3：a+2 的怪也打——但不打「洞穴类」（名字含 Hole）和 Wasp（种名由 vision 名字模板匹配得到，见 bot/templates/）
EXTRA_AVOID_SPECIES = ("wasp", "hole")
MAP_PX_SCALE = 140.0      # 小地图 1 像素 ≈ 140 世界像素（估算；用于把怪物屏幕位置换算成绝对小地图位置）
MOB_MEM_TTL = 120.0       # 「记住的怪」绝对位置有效时间(s)：死后这么久内都赶回去
RUSH_GOAL_DIST = 6        # 赶回旧位置的 BFS 距离 ≤ 这个值（小地图像素）算到了
IGNORE_KEEP_OUT = 150       # v1.2：被忽略的小怪（rank ≤ a-1）不追不打，但贴到这么近还是会撞上挨打 → 轻微让开

# 锁敌：选定目标后一直打同一只，直到它连续不见 LOCK_LOST_GRACE 秒（视为已打死）才换下一只
LOCK_MATCH_RADIUS = 90       # 相邻两帧判定「同一只」的最大位移(px)
LOCK_LOST_GRACE = 1.0        # 目标连续看不见多久算已死(s)
LOCK_GIVEUP_DIST = 650       # 锁定目标跑出这个距离 → 放弃锁定(px)

# 小地图导航（v1.7）：鼠标悬停右上角小地图 → 展开成 ~226x226 大地图 → 解析通道做 BFS →
#   「从出生点在通道里走最远能到的地方」= 地图深处 → 游走时朝那里走。
NAV_ENABLED = True
NAV_EVERY = 4.0              # 读到的导航方向有效期内（NAV_TTL）不再读；过期后最多隔这么久「瞄一眼」小地图
NAV_HOVER = (1220, 52)       # 悬停点（实测小图范围 ≈ x1184..1258, y4..100；移到 (1218,55) 可展开）
NAV_HOVER_WAIT = 0.28        # 悬停后首次等待秒数（之后每 0.15s 轮询一次是否展开，最多 4 次 ≈0.75s）；读完立刻挪回鼠标操作
NAV_TTL = 15.0                # 读到的导航方向多久内有效(s)；过期退回 deep_dir（看到高级怪方向）
NAV_ROAM_CHANGE = 0.7        # 有导航方向时 roam 重选方向间隔(s)
NAV_SPREAD = 0.30            # 有导航方向时允许的随机偏角(rad)（先按 0 试，遇墙再在 ±SPREAD 找）
NAV_ARRIVED_PX = 12          # 距最深处 <= 该步数 → 认为已到深处，改为自由游走
NAV_MIN_SIDE = 205           # 展开后地图方块的边长下限（动画中途只有 160~190，要等它展开到满）

# 深入地图 > 打怪（v1.8）：平时一直朝小地图深处走，只有「附近所有怪都和主装备同稀有度 a」才停下来打
DEPTH_FIRST = True
FIGHT_NEAR_RADIUS = 480      # 判定「附近」的半径(px)
DEPTH_MIN_PRIORITY = 3       # v1.3.2：赶路阶段附近（FIGHT_NEAR_RADIUS 内）至少这么多只 a+1 怪才停下来打；不够就一直深入，且这阶段不锁 a 怪
LOOT_RADIUS_DEEP = 150       # 深入途中只捡这么近的掉落（远的不管，继续赶路）
# v1.3 捡掉落防乱动：锁定一个掉落点过去（不每帧换最近的那个）；站在掉落堆里就原地等自动吸走
LOOT_REACH = 16              # 距掉落点 <= 该距离（px）算踩到/吸到，不再挪
LOOT_MATCH_RADIUS = 70       # 相邻两帧判定「还是锁定的那个掉落」的最大位移(px)
LOOT_LOCK_TIME = 1.5         # 一个掉落点最多锁定追这么久(s)，超时重选（被墙挡住/拿不到时）
LOOT_GRACE = 0.35            # 锁定目标短暂丢检（遮挡/闪烁）还能继续朝它走多久(s)

# 卡住自救（v1.8）：位置长时间不动 → 换一边绕 + 挑最空的方向逃
STUCK_POS_WINDOW = 9.0       # 这么多秒小地图坐标都没变化 → 判定卡住(s)
STUCK_POS_PX = 3.0           # 位置变化超过这么多「小地图像素」(按 218 宽换算)才算有在动
UNSTICK_DETOUR_TIME = 1.6    # 卡住后「挑最空方向逃」持续多久(s)
ROAM_FREE_MIN = 150          # 方向自由度判定：前方这个距离(px)内没墙才算「能走」(沿墙绕行用)
DETOUR_COMMIT_TIME = 1.2     # v1.8.3：扇扫绕墙选出的方向承诺走这么久(s)，期间没被堵就不重选（防左右横跳）

# 死亡整理节奏：每死 GEAR_EVERY_DEATHS 次回到主界面整理一次装备（Clear→合成→装配）；0 = 关闭
GEAR_EVERY_DEATHS = 5

FARM_RARITIES = {"Common"}   # 基础可打稀有度（实际可打集合由 brain.allowed_rarities 动态计算）
LOW_HP = 0.20                # 血量低于该比例：只把 Common/Unusual 当可打，其余都当危险源，等回血
LOW_HP_FARM = {"Common", "Unusual"}
RETREAT_HP = LOW_HP          # 血量低于该比例撤退（等回血）
RETREAT_HYSTERESIS = 0.12    # 回血到 RETREAT_HP + 该值才恢复进攻
RETREAT_MAX_TIME = 10.0      # v1.8.2：低血硬躲超过这么久血量还没回升 → 放弃硬躲（原地躲回不了血，别僵死）
RETREAT_HP_EPS = 0.03        #        血量比躲避开始时高这么多才算「在回血」
RETREAT_GIVEUP_TIME = 20.0   #        放弃硬躲后这么久内不再进入 retreat（回去赶路/打怪，死就死、复活回满）
AVOID_RADIUS = 150          # 非目标怪物/障碍的规避半径(px)
AVOID_OVERRIDE_RADIUS = 95  # 小于该距离立刻脱离
ATTACK_RANGE = 85           # 视为"贴身可打"的距离
APPROACH_ATTACK_RANGE = 190 # 小于该距离即可按住攻击
ORBIT_RADIUS = 70           # 基础绕怪半径(px)：锁定目标后想保持的距离（Common 怪）
# ---------- v1.1 绕着打：能打到怪、怪打不到自己（自适应绕怪半径） ----------
# 怪越大（稀有度越高）体型越大 → 基础绕怪半径往上加，避免贴脸；之后按「打没打到 / 挨没挨打」自动微调
ORBIT_RADIUS_EXTRA = {"Common": 0, "Unusual": 10, "Rare": 18, "Epic": 26,
                      "Legendary": 34, "Mythic": 42, "Ultra": 50, "Super": 58, "unknown": 20}
ORBIT_RADIUS_MIN = 46        # 自适应收紧下限(px)（再近就贴脸了）
ORBIT_BACKOFF_STEP = 14      # 自己掉血（被怪打到）→ 绕怪半径立刻加大这么多
ORBIT_BACKOFF_MAX = 70       # 绕怪半径最多比基础值大这么多
ORBIT_TIGHTEN_STEP = 6       # 一段时间没打到怪 → 绕怪半径收紧这么多（「尽量能打到怪」）
ORBIT_TIGHTEN_AFTER = 1.0    # 多久没看到目标掉血算「打不到」(s)
ORBIT_ENTER_MARGIN = 14      # 进入绕圈状态的距离 = max(ATTACK_RANGE, standoff + 该值)
ORBIT_HURT_DROP = 0.02       # 自己血量一帧掉这么多 ≈ 被怪打到（约 1px 血条）
ORBIT_TANGENT = 0.9          # 切向（绕圈）权重
ORBIT_RADIAL = 0.75          # 径向（调距离）权重
ORBIT_RADIAL_GAIN = 28.0     # 距离误差 → 径向权重换算（误差 28px = 满权重 1）
ORBIT_WALL_CHECK = 90        # 切向方向这么远内有墙 → 换绕行方向(px)
ORBIT_FLIP_COOLDOWN = 1.2    # 换绕行方向的最小间隔(s)，防左右来回翻
ORBIT_CHASE_TANGENT = 0.45   # 追怪时的切向分量（螺旋靠近，不正面冲）
# ---------- v1.1.2 启动 / 慢镜像域名（备用域名走 Cloudflare，首屏加载实测要 40~60s，偶尔会卡死） ----------
STARTUP_TIMEOUT = 150.0      # 打开游戏首页的总等待上限(s)：轮询就绪，卡住会自动重新导航
STARTUP_RENAV_AFTER = 35.0   # 开始加载后多久还没就绪 → 重新导航一次(s)
STARTUP_GOTO_TIMEOUT = 25.0  # 单次 goto(wait_until="commit") 的超时(s)
STARTUP_ENTER_TIMEOUT = 45.0 # 页面就绪后等 .play-btn / 进入游戏的最长时间(s)
# ---------- v1.1.2 内存不足保护（实测每个浏览器实例约 600~800MB commit；本机 pagefile 只有 1GB 且写满时第二个实例直接 MemoryError） ----------
LOW_MEM_WARN_MB = 900        # 可提交(commit)余量低于这个值 → 启动时打警告
MAX_BAD_FRAMES = 30          # 连续这么多帧拿不到截图/解码失败 → 判定内存不足，报错退出（不再静默 0 帧空转）


def mem_info():
    """返回 (可用物理内存MB, 可提交(commit)余量MB)；Windows 用 GlobalMemoryStatusEx，其它平台读 /proc/meminfo；读不到给 (None, None)。"""
    try:
        import ctypes
        from ctypes import wintypes

        class _MS(ctypes.Structure):
            _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        m = _MS()
        m.dwLength = ctypes.sizeof(_MS)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return int(m.ullAvailPhys // (1024 * 1024)), int(m.ullAvailPageFile // (1024 * 1024))
    except Exception:
        pass
    try:
        d = {}
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":", 1)
                d[k] = int(v.split()[0]) // 1024
        return d.get("MemAvailable"), None
    except Exception:
        pass
    return None, None
MOVE_RADIUS = 240           # 鼠标相对屏幕中心的最大偏移
CLAMP = (300, 190, 1000, 615)   # 鼠标允许落点范围 (x0,y0,x1,y1)，避开 HUD
MAX_TARGET_DIST = 520       # 超过该距离的怪不追
TARGET_LOST_GRACE = 1.2     # 目标消失后去最后位置扫荡的时长(s)
STUCK_TIME = 1.6            # 追击无进展判定卡住的时间(s)
ROAM_CHANGE = 2.6           # 游走换向时间(s)
DEEP_PUSH = True            # HP > LOW_HP 时游走尽量往地图深处（高级怪多的方向）走
DEEP_SPREAD = 0.85          # 朝深处游走时允许的方向偏角(rad)
LOOP_HZ = 10                # 主循环频率
NICK = "GardenBot"
# 槽位数（v1.1 自适应）：zorr 的槽位数随等级解锁会变（网上零散数据：220 级 13 槽、255 级 15 槽，没有公开完整表），
# 所以不写死：每次整理装备时直接读 build 区 .petal.slot 的个数（loadout.read_slots）；读不到才用下面这个兜底值
LOADOUT_SLOTS = 6           # 兜底槽位数（读 DOM 失败时用）
LOADOUT_SLOTS_MAX = 30      # 槽位上限保护（读错时不会一口气装几十张）
# 持有最高稀有度 a 的花瓣 → 不捡 rank <= a-2 的掉落、不用 rank <= a-2 的花瓣合成（v1.1）
OWNED_SKIP_BELOW = 2
# 合成：只要同稀有度同种花瓣 >=5 就尝试合成（失败的摧毁损毁已在代码里按「不够 5 就停」处理）
CRAFT_SOURCES = ("Common", "Unusual", "Rare")   # 允许被消耗来合成的来源稀有度（Common→Unusual, Unusual→Rare, Rare→Epic）
CRAFT_MAX_ROUNDS = 30       # v1.3.1：单次整理最多合成几次（原来 8 次，且每次都从列表顶部重扫 → 只合得到首字母 A/B 的）
CRAFT_MAX_CLICKS = 6        # v1.3.1：同一张卡最多点几次（点一次上一片，多点到合成台满 5 片 / 再点数量不变为止）
# v1.3.1：遍历背包只遍历最高的前 N 个稀有度档（如最高 Epic → 扫 Epic / Rare / Unusual，遇到 Common 就停）
INVENTORY_SCAN_TIERS = 3
# 装配策略：优先高稀有度非蛋花瓣；蛋类（*Egg）最多 1 个；至少装 1 个有回血/护盾作用的花瓣
# 排除会坑自己的花瓣：Pollen 掉在地上留毒雾，自己踩上去持续掉血（实测 HP 0.96→0.29 且不回血）
LOADOUT_AVOID = {"Pollen"}
# 同稀有度内的优先装配顺序（不认识的排最后；单复数容错：Pea / Peas 都认）
LOADOUT_PREFER = ["Flower", "Peas", "Basic", "Stinger", "Missile", "Rose", "Leaf", "Sunflower", "Magic Rose",
                  "Rocket", "Tomato", "Wound", "Fang", "Bamboo", "Corn", "Dandelion",
                  "Faster", "Light", "Third Eye", "Orange", "Web", "Avocado", "Wing"]
# v1.3 装配按「定位」挑：
#   heal＝tooltip 描述含 HEAL_KEYWORDS；dps＝描述含 DAMAGE_KEYWORDS 或名字在 LOADOUT_DPS_NAMES 里；egg＝名字以 Egg 结尾；其余算 utility。
#   规则：先保底 1 个 heal → 优先装 dps（输出）→ 宠物蛋最多 1 个 → utility（加速/扩大视野/减速等功能类）最多 LOADOUT_UTILITY_CAP 个，
#   剩下的槽位优先装其他输出/回血；同档内仍按 稀有度 → 不重复 → LOADOUT_PREFER。
# （v1.3 反思：之前拿着一背包 Rare 的 Stinger（大伤害）/Wing 不装，反而按旧优先表装了 Faster/Light/Web 这类功能件；
#   另外 _scan_inventory 固定滚 6 页只读到 90/145 张卡，后半包 R 级卡根本没看到）
DAMAGE_KEYWORDS = ("damage", "explosive", "lethal", "puncture")
LOADOUT_DPS_NAMES = ["Stinger", "Missile", "Peas", "Pea", "Basic", "Rocket", "Tomato", "Wound", "Fang",
                     "Bamboo", "Corn", "Dandelion", "Flower", "Spike", "Needle"]
LOADOUT_UTILITY_CAP = 2
# 回血类花瓣识别：tooltip 的 desc 里出现这些词（"Heals you when consumed." / "Gives you shielding passively."）
HEAL_KEYWORDS = ("heal", "shield", "regen", "restore")

# 非目标怪的"危险半径"（按稀有度估计体型/威胁；实测 Super 训练假人半径 ~190px）
RARITY_AVOID_RADIUS = {
    "Common": 105, "Unusual": 230, "Rare": 270, "Epic": 310,
    "Legendary": 350, "Mythic": 390, "Ultra": 430, "Super": 480,
}
HAZARD_RADIUS_UNKNOWN = 550   # 未识别稀有度（如 Omega 等超稀有假人）按最大体型回避
