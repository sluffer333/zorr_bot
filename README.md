# zorr.pro 自动打怪机器人・Release V1.1.1

用 Python 打开一个 Chromium 浏览器进 [https://zorr.pro](https://zorr.pro) ，靠截图识别画面、自动移动鼠标键盘帮你玩游戏：

往地图深处走、锁怪打怪、捡掉落、低血撤退、死亡自动复活，每死几次自动整理背包（卸下 → 合成 → 重新装配）。

不注入、不改游戏文件，对游戏来说就是一个普通浏览器窗口。



***

## 1. 安装（只用装过 Python 的电脑）

要求：Windows /macOS/ Linux，Python 3.10 以上（开发时用 3.13）。

打开命令行（Windows：在文件夹地址栏输入 `cmd` 回车，或开 PowerShell），依次执行：



```
python -m pip install playwright numpy opencv-python
python -m playwright install chromium
```



* 第 1 行装 3 个库；第 2 行下载脚本自带的 Chromium 浏览器（**必须执行**，只用系统里的 Chrome/Edge 不行）。

* 装得慢或卡住就换国内镜像再跑第 2 行：

  PowerShell：`$env:PLAYWRIGHT_DOWNLOAD_HOST="https://npmmirror.com/mirrors/playwright"` 后再执行第 2 行

  cmd：`set PLAYWRIGHT_DOWNLOAD_HOST=https://npmmirror.com/mirrors/playwright` 后再执行第 2 行

自检（输出 `OK` 即装好）：



```
python -c "import cv2, numpy, playwright; print('OK')"
```

> 如果你的
> `python`
> 命令提示找不到，把下面所有
> `python`
> 换成
> `py`
> 试试，或重装 Python 时勾选 “Add python.exe to PATH”。

## 2. 运行

在**本 README 所在的文件夹**里打开命令行：



```
python run_bot.py --seconds 120
```

会弹出一个浏览器窗口自己玩 120 秒然后退出。常用参数：



| 参数                      | 作用                                                                                       |
| ----------------------- | ---------------------------------------------------------------------------------------- |
| `--seconds N`           | 运行 N 秒后自己停（默认 120；`0` = 一直跑，`Ctrl+C` 停）                                                  |
| `--background`          | **挂后台**：窗口挪到屏幕外，不挡视线不抢焦点，可以接着干别的（推荐挂机用）                                                  |
| `--headless`            | 完全不显示窗口（速度一样，但出问题看不到画面）                                                                  |
| `--debug-every N`       | 每 N 帧存一张标注图到 `debug\`（默认 20；`0` = 不存）                                                    |
| `--gear-every-deaths N` | 每死 N 次整理一次装备（默认 5；`0` = 从不整理）                                                            |
| `--nick 名字`             | 游客昵称（默认 `GardenBot`）                                                                     |
| `--domain 域名`           | 在哪个游戏域名上打（默认 `zorr.pro`）。zorr 有十几个指向相同的备用域名，且**不同域名的账号互不相通**，所以可以每个域名开一个号、同时开多个窗口并行打（见下） |

例子：



```
python run_bot.py --seconds 0 --background --debug-every 0     挂后台一直打
python run_bot.py --seconds 60 --headless                       无窗口试跑 1 分钟
python run_bot.py --seconds 300 --debug-every 30               看调试图排查
python run_bot.py --seconds 0 --background --domain 备用域名A   在备用域名 A 上开另一个号
```

**并行多开**：在不同命令行窗口里各跑一条，用 `--domain` 区分域名即可，例如：



```
python run_bot.py --seconds 0 --background --domain 备用域名A
python run_bot.py --seconds 0 --background --domain 备用域名B
```

每个域名自动使用自己的一套文件，互不干扰：`profile_备用域名\`（账号存档）、`logs_备用域名\`、`debug_备用域名\`、

`loadout_state_备用域名.json`、`gear_progress_备用域名.json`（默认的 `zorr.pro` 仍用不带后缀的原文件名）。

多开时建议加 `--background` 或 `--headless`，并且每个域名首次运行都是全新的游客号（从新手引导开始）。

**登录已有账号（**`login.py`**）**：默认每个域名的 `profile` 都是游客号。想用自己注册的账号时：



```
python login.py                       # 默认 zorr.pro
python login.py --domain 备用域名A     # 在备用域名 A 上登录（另一个账号）
```

`login.py` 只负责打开浏览器窗口并载入该域名的 profile，**登录（账号密码 / 验证码等）完全由你自己在窗口里操作**；登录完成后关掉浏览器窗口（或回命令行按回车）就行。之后用同一个 `--domain` 跑 `run_bot.py`，用的就是这个已登录的账号。一个域名一个账号，不同域名互不相通。



* 有窗口运行时**不要点最小化**（会被系统暂停渲染导致卡住）；要么用 `--background`，要么用 `--headless`。

* 有窗口模式需要屏幕分辨率至少 1300×860；`--background` / `--headless` 没有这个要求。

## 3. 它替你做什么



* **新手引导**：第 1～8 步（移动、攻击、防御、换花瓣、捡花瓣、拖拽装备、合成）自动完成；第 9 步「天赋」要等升级拿到点数后手动点，不影响继续玩。

* **深入地图优先**：鼠标偶尔悬停右上角小地图「瞄一眼」，算出离出生点最远的方向一直往里走；只有附近所有怪都和你的主装备同稀有度才停下来打。

* **锁敌打怪**：锁定一只就一直打到它死再换下一只，不来回换目标。

* **稀有度分档**（装了 5 个及以上同稀有度 a 的花瓣时）：忽略 ≤a−1 级的怪，优先打 a+1 级的怪，也能打 a 级的怪，躲开 ≥a+2 级的怪。没凑满 5 个时按「装 1 个 Unusual 不怕 Unusual、装 3 个不怕 Rare…」的旧阶梯。

* **绕着打**：锁定后保持一个「刚好够得着」的距离绕圈走位（切向绕圈 + 径向调距）。不同稀有度的怪初始绕怪半径不同；打到了就维持、一段时间打不到就慢慢贴近，被怪打到就立刻退开一点并换绕行方向；绕行方向固定不左右乱翻，切向被墙堵住才换边。追怪时也是带切向分量的螺旋靠近，不正面冲脸。

* **只捡 / 只合成有用的**：持有最高稀有度 a 的花瓣时，不捡 ≤a−2 级的掉落，也不用 ≤a−2 级的花瓣去合成（紫色气泡按 Common 算）。

* **槽位自适应**：花瓣槽位数会随等级变多（网上可查到的数据：220 级约 13 槽、255 级约 15 槽）。脚本不写死槽位数，每次整理装备时直接数页面上的槽位，有几个槽就装几张。

* **保命**：血量 <20% 时把除 Common/Unusual 外的怪都当危险源，撤退等回血（回上来继续打）。尽量不原地僵死。

* **死亡处理**：自动点 Continue 复活；每死 5 次回到主界面时整理装备：Clear 全部卸下 → 滚一遍背包 → 同种同稀有度 ≥5 就尝试合成（失败会损耗几个元素，正常）→ 按策略重新装配。

* **装配策略**：高稀有度优先、尽量不重复、宠物蛋最多 1 个、至少 1 个回血 / 护盾花瓣、不装 Pollen（毒雾伤自己）、持有高稀有度时不装 / 不合低一级的东西；同稀有度内按 `config.py` 的 `LOADOUT_PREFER` 顺序挑（当前前两位是 Flower、Peas）。

* **卡住自救**：位置多秒不动就换方向绕出来。

## 4. 文件夹里有什么



| 文件           | 作用                             |
| ------------ | ------------------------------ |
| `run_bot.py` | **主程序**，从它启动                   |
| `login.py`   | 手动登录已有账号：只开浏览器载入 profile，登录自己来 |
| `config.py`  | 所有可调参数（见第 6 节）                 |
| `brain.py`   | 决策：什么时候走、打哪只、怎么绕               |
| `vision.py`  | 看画面：血量、怪、掉落、墙                  |
| `minimap.py` | 读小地图，找「往深处走」的方向                |
| `loadout.py` | 整理背包：卸下、合成、装配                  |
| `session.py` | 浏览器会话：开关页面、点击、截图               |

运行后会自动多出这些（可以随时删，下次自动重建）：



* `profile\` —— 浏览器存档，也就是你的游客账号。**删掉它 = 换一个新的游客账号（从新手引导重新开始）**

* `logs\bot.log` —— 运行日志

* `debug\` —— 调试图（`nav_last.png` 是最近一次小地图识别结果）

* `loadout_state.json` / `gear_progress.json` —— 记住当前装备与「已死几次」

## 5. 常见问题



* **报&#x20;**`Executable doesn't exist`**&#x20;/ 找不到浏览器**：漏了 `python -m playwright install chromium`。

* **第一次运行要等一会儿**：游戏要下载资源，属正常。

* **窗口一弹出来就关了 / 报错**：把命令行里的报错截图发出来；或先用 `--seconds 60 --debug-every 10` 跑一次看 `debug\` 里的图。

* **电脑很卡 / 浏览器崩溃**：脚本比较吃内存，关掉别的占内存程序；用 `--headless` 省一点显存 / 窗口开销。

* **想换号 / 用已有账号**：想用注册好的账号 → 先 `python login.py`（可加 `--domain`）在弹出来的窗口里手动登录一次，之后 `run_bot.py` 就自动用这个号；想要全新游客号 → 删掉对应域名的 `profile\`（或 `profile_域名\`）文件夹再运行。

* **会被怪打死吗**：会。这脚本就是挂机刷怪的，死了自动复活继续，别在意。

* **想手动玩一会儿**：先 `Ctrl+C` 停掉脚本，同一个 `profile\` 里的存档还在。

* 挂机脚本可能违反游戏规则，账号风险自行承担；只建议小号 / 娱乐使用。

## 6. 想改行为？改 `config.py`

用记事本打开 `config.py`，改数字保存后重启脚本即可。常用的：



| 参数                  | 默认                       | 含义                                              |
| ------------------- | ------------------------ | ----------------------------------------------- |
| `GEAR_EVERY_DEATHS` | 5                        | 每死几次整理一次装备（0 = 从不）                              |
| `LOW_HP`            | 0.20                     | 血量低于 20% 撤退等回血                                  |
| `HIGH_EQUIP_NEED`   | 5                        | 凑够几个同稀有度花瓣才启动「分档打怪」规则                           |
| `DEPTH_FIRST`       | True                     | 深入地图优先（False = 看到怪就打）                           |
| `NAV_ENABLED`       | True                     | 用小地图导航找深处（False = 不用小地图）                        |
| `CRAFT_SOURCES`     | Common/Unusual/Rare      | 允许拿去合成的稀有度来源                                    |
| `OWNED_SKIP_BELOW`  | 2                        | 持有最高稀有度 a 时，不捡 / 不用 ≤ a−这个数 的花瓣（2 = 不捡不合成 ≤a−2） |
| `LOADOUT_PREFER`    | `Flower, Peas, Basic, …` | 同稀有度内的优先装配顺序（单复数都认：Pea/Peas）                    |
| `ORBIT_RADIUS`      | 70                       | 绕怪基础半径（其余 `ORBIT_*` 是绕着打的自适应参数）                 |
| `LOADOUT_AVOID`     | `Pollen`                 | 永远不装的花瓣名字                                       |
| `NICK`              | GardenBot                | 游客昵称                                            |

其余参数上面都有中文注释。

## 7. 版本

当前版本：**Release V1.1.1**（2026-12-30）



* **Release V1.1.1**：


  * 新增 `login.py`：只负责打开浏览器窗口、载入指定域名的 profile 并打开游戏首页，**登录由你自己在窗口里完成**；支持 `--domain`（默认 `zorr.pro`），与 `run_bot.py` 用同一个 `--domain` 即共用同一套 profile / 账号。不改任何打怪逻辑。

* **Release V1.1**：


  * 槽位数量自适应（按等级解锁会变）：整理装备时直接读页面上的槽位数，不再写死 6 个；

  * 持有最高稀有度 a 时，不捡 ≤a−2 的掉落、不用 ≤a−2 的花瓣合成；

  * 打怪改成「绕着打」：按稀有度定初始绕怪半径，自适应贴近 / 退开，固定绕行方向、被墙堵或挨打才换边，追怪螺旋靠近；

  * `config.py` 新增同稀有度优先装配表 `LOADOUT_PREFER`（当前含 Flower、Peas）。

* **Release V1.0.1**：新增 `--domain` 参数（默认 `zorr.pro`）。不同备用域名可各登一个号、各自独立目录，支持同一台电脑并行多开；其余逻辑不变。

* **Release V1.0**：首次发行。

* 以后新版本从这里往下加。