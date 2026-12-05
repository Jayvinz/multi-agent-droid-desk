# 多 Agent 安卓工位（Multi-Agent Droid Desk）

<img src="assets/multi-agent-droid-desk-icon-512.png" width="96" alt="多 Agent 安卓工位图标">

一个给 AI Agent 用的技能：多个 agent 通过 `adb` 抢同一批 Android 设备时，它来定先后——
一台设备一个工位，一次一份占用。

**中文** | [English](README.md)

多个 agent 通过 `adb` 共享 Android 设备时的仲裁机制——一台设备一个工位，谁占着谁说了算，
其余排队。

一台机器、两个 agent、一部手机：agent A 正在点着走结账流程，agent B 在背后跑 `adb install`，
截回来的图就是错的界面。或者一个 tracer 在持有设备时挂掉，此后谁也用不了这台设备，
除非拔线。

名字就是适用范围：**multi-agent** 多个干活的智能体、**droid** 安卓设备、
**desk** 共享的工位。*lease* 是机制——一张写明“你现在坐在这个工位上”的凭据。
中文名：**多 Agent 安卓工位**。

## 为什么叫这个名字

真正承重的是 **agent**。这个 skill 之所以存在，是因为**不止一个 agent** 在抢同一批设备，
而不是某个 agent 需要给自己的手机配个助手。看到名字就应该能猜到意图：多个 agent、
安卓设备、每个占一个共享工位。

词序也是刻意的：先说对象（`multi-agent`），再说是哪个垂直领域（`droid`），最后才是比喻
（`desk`）。别人在一列 skill 里扫过去，先看到「这是给谁用的」，再看到「它碰什么硬件」。

这个意图也解释了它**不该**叫什么：

| 没叫成 | 原因 |
|---|---|
| `android-device-lease`（1.0 的名字） | 只说了机制。它同时还管排队、崩溃回收、设备池、维护闸门——占用只是做法，不是目的。 |
| `android-device-manager` | `Device Manager` 是 Android Studio 自带的工具名（AVD、物理设备、云设备），必然混淆。 |
| `droid-desk` | 已被一个 4900 星的「手机当 Linux 桌面」项目占用，另有一个 8 星的「本地 Android 开发助手」与本项目功能重叠。 |
| `multi-droid-desk`（中间用过的名字） | 读起来像「多设备」，那是错的那根轴。管多设备的工具满地都是；协调多 agent 的几乎没有。 |
| `multi-droid-agent-desk`（同样被否） | 长度一样，却把真正承重的词埋在中间。既然词序会被读，就让 `multi-agent` 打头。 |

**代价也直说。** `multi-agent` 是生态里最挤的前缀（GitHub 约 20.7 万个仓库，而 `droid`
只有约 3.1 万），放开头在裸的仓库搜索里确实吃亏。这个反对意见最终输掉了：这里的分辨度来自
完整的三词串和它实际做的事，不是第一个词。搜「multi-agent」的人不会找到它；但那个有真实
问题的人——多个 agent、一套安卓设备——读到这个名字就知道是它。

**两处存放，各司其职。** 决定「现在谁占着这台设备」的登记簿放在设备上，主机之间没法对它有
分歧；而 host 侧索引——池定义和 agent 亲和性记录——属于用户级应用状态，放在平台自己的位置
（Windows 是 `%LOCALAPPDATA%\multi-agent-droid-desk`，其他系统是
`$XDG_STATE_HOME/multi-agent-droid-desk`），**不放进任何单一 agent 的配置目录**。
要让多台主机共用一份索引，用 `MULTI_AGENT_DROID_DESK_STATE` 覆盖。`desk.py env` 会打印
两个路径，以及状态路径是从哪来的。

这个 skill 把**占用登记簿放在设备本身上**（`/data/local/tmp/.multi-agent-droid-desk`），
于是任何一个能用 `adb` 连进来的 agent，在任意主机上看到的都是同一份真相。
不需要守护进程，不需要数据库，也没有会各自漂移的 host 侧锁文件。

**就算你是一个人，也要先占用。**「一个 agent 一台设备」不是豁免条件——它就是常态，
而且正是并行结束后你会回到的状态。你坐在这个位置，无法知道另一个 agent 是不是正要开始
动这台设备；而你跳过的那次占用，也挡不住任何人。每条命令多打印一行的成本很小；而另一种
代价是：跑在别人装到一半的包上，跑通了，然后给出一个很有说服力的错误结论。只为完全不碰
设备的活儿跳过它：gradle、git、改源码。

```
$ python scripts/desk.py list
127.0.0.1:21503          INTERACTIVE garen-5180           hb:2s      eta 5m         tap through checkout
emulator-5554            FREE      available

$ python scripts/desk.py list
127.0.0.1:21503          SHARED    2 concurrent
    garen-21264 | background | install debug apk
    garen-25804 | shared     | read build props
```

## 它保证了什么

| 特性 | 做法 |
|---|---|
| 互斥 | 设备上的 `mkdir` 是原子的 create-if-not-exists，只有一个调用方能建成 |
| 崩溃自愈 | 心跳 + TTL（默认 150 秒）；死掉的 agent 留下的占用会被自动回收 |
| 公平排队 | 等待者登记优先级后带退避轮询；独占优先于并发，同优先级先到先得 |
| 摧毁会话的操作要过闸门 | `maintain` **先关入口**再排空，最后才重启 —— 顺序绝不反过来 |
| 拔线与重启都不丢 | 登记簿在设备磁盘上；屏障靠 `boot_id` 自动清除 |
| 调用开销低 | 一条命令一行输出，用退出码而不是解析文本 |

## 安装

### 给 AI Agent 的一键安装语句

复制下面这段话，粘贴给你的 agent。这段话与具体 agent 无关，只要求它克隆、复制、确认：

> 请帮我安装 multi-agent-droid-desk 技能：克隆仓库
> https://github.com/Jayvinz/multi-agent-droid-desk ，把其中的 `multi-agent-droid-desk/`
> 目录整个复制到本 Agent 加载用户级 `SKILL.md` 技能的目录（父目录不存在就创建）。
> 完成后确认安装路径下 SKILL.md 存在，并把路径告诉我。

### GUI 安装（WorkBuddy）

在 WorkBuddy 里可以直接从界面安装，不用手动复制文件：

1. 点击左侧栏的「专家·技能·连接器」，切换到「技能」标签。
2. 搜索「多 Agent 安卓工位」（或英文名「Multi-Agent Droid Desk」）。
3. 点进去安装，然后用本节末尾的方法验证。

### 手动安装

仓库根**不是**技能目录 —— 技能本体在 `multi-agent-droid-desk/` 子目录里，
因为仓库同时还要放 README、变更日志和许可证。先 clone，再把技能目录链接进 skills 目录：

```bash
git clone https://github.com/Jayvinz/multi-agent-droid-desk ~/src/multi-agent-droid-desk
ln -s ~/src/multi-agent-droid-desk/multi-agent-droid-desk \
      ~/.workbuddy/skills/multi-agent-droid-desk
```

Windows 上没有软链权限时，改为直接复制目录：

```bash
git clone https://github.com/Jayvinz/multi-agent-droid-desk "$HOME/src/multi-agent-droid-desk"
cp -r "$HOME/src/multi-agent-droid-desk/multi-agent-droid-desk" \
      "$HOME/.workbuddy/skills/multi-agent-droid-desk"
```

安装后 `SKILL.md` 必须恰好在一层目录下 ——
`~/.workbuddy/skills/multi-agent-droid-desk/SKILL.md`。如果嵌套成了
`multi-agent-droid-desk/multi-agent-droid-desk/`，技能不会被发现。

如果某台设备上还留着名字改动之前写的登记簿，手工删掉即可：
`adb -s <serial> shell rm -rf /data/local/tmp/.multi-agent-droid-desk`。这个 skill 不查找、
也不迁移任何遗留路径 —— 没有存量用户需要保护。

依赖：`adb` 在 `PATH` 上（或设置了 `ANDROID_HOME`/`ANDROID_SDK_ROOT`），Python 3.8+。
无第三方依赖。

验证本机与所有已连接设备都能承载登记簿（不带设备参数 —— 它会检查全部）：

```bash
python ~/.workbuddy/skills/multi-agent-droid-desk/scripts/desk.py doctor
```

### 验证安装

对你的 agent 说一句：

> 现在谁占着 21503 那台设备？后面排了几个？

如果技能接上了，它会先查 `desk.py list` 再动设备。如果它直接上 `adb`，说明技能没被加载——
先确认 `SKILL.md` 在技能目录下一层，没有嵌套。

## 快速开始

```bash
DROID=~/.workbuddy/skills/multi-agent-droid-desk/scripts/desk.py   # 脚本路径；占用 id 是 --lease 后面的值

python "$DROID" list                                            # 谁占着什么
python "$DROID" acquire -d 21503 --mode interactive \
    --task "tap through checkout" --eta 300                     # 占用
python "$DROID" heartbeat -d 21503 --lease L-abc123             # 保持存活
python "$DROID" release   -d 21503 --lease L-abc123 --outcome ok
```

或者用一个命令把占用包起来，这样永远不会泄漏：

```bash
python "$DROID" run -d 21503 --mode analysis --task "trace cold start" --eta 600 -- \
    adb -s 21503 logcat -d -t 200 > logcat.txt
```

## 模式

| 模式 | 类别 | 默认优先级 | 用于 |
|---|---|---|---|
| `interactive` | 独占 | 80 | 点击、滑动、输入、看截图做判断 |
| `analysis` | 独占 | 60 | frida/objection、调试器、logcat 循环、逆向分析 |
| `exclusive` | 独占 | 60 | 你自己任何需要独占设备的任务 |
| `background` | 并发 | 30 | install、push、pull、清数据、改设置 |
| `shared` | 并发 | 20 | 读一个属性或截一张图 |

独占会挡住所有人。并发模式下的多个占用可以并行，但要让路给独占任务。
这就是为什么一次 install 不会污染别人的 UI 走查，同时也不必把每个后台任务都串成一条队。

## 设备池

设备本身的差异很重要时，点名是对的。不重要时——比如「随便找台手机跑一遍 UI 测试」——池负责
挑一台空闲的，只有全都被占了才排队。

```bash
python scripts/desk.py pool add lab --match 21503 --match d7b5cbfe   # 每个项目定义一次
python scripts/desk.py acquire --pool lab --mode interactive --task "走一遍结账"
python scripts/desk.py pool list                                      # 成员与占用情况
```

选择顺序：

1. **本 agent 上次用的那台，若空闲** —— 池按 agent 记亲和，后续任务回到环境已就绪的设备
2. **任一空闲成员**，最久未用的优先 —— 能用优先于亲和
3. **全被占** —— 在整个池范围内排队，谁先空出来谁被接手

`--sticky` 会改为等待自己那台而不迁移（在池上设 `--sticky-default` 可把它变成默认规则）。
池按工作目录分组、存在 host 上，因此是单主机设计，两台机器就是两套索引。
设备级互斥不受影响 —— 设备端 `mkdir` 锁依然保证同一台设备不会有两份独占占用。

## 退出码

| 码 | 含义 | 该怎么做 |
|---|---|---|
| `0` | 已持有 | 继续 |
| `4` | 忙 / 超时 | 先做 host 侧的事，用更大的 `--wait` 重试 |
| `5` | 你的占用没了 | 立刻停止操作设备，重新占用 |
| `6` | 维护中 | 等待，或问是谁在重启 |
| `7` | 设备离线 | `wait-online`，然后用**同一个** `lease_id` 重试 |

退出码 7 不是 5。`7` 表示连不上 —— 你的占用大概率还在你手上，别急着重占。
只有退出码 `5` 才说明占用真的没了（过期被回收，或被别人 `steal`），那时才需要重新占用。

## 重启与关机

重启会摧毁每个 agent 的会话，所以它有自己的原语：

```bash
python "$DROID" maintain -d 21503 --kind reboot --reason "kernel params" --wait 180
```

它先关入口（新请求拿到退出码 6），请持有者收尾，等他们排空后才动手。
如果在 `--wait` 内没排空，**什么都不会发生**，入口重新打开。
`--force` 会打断持有者；只对卡死的 agent 使用。

## 仓库结构

```
multi-agent-droid-desk/
├── README.md                        # 英文说明
├── README.zh-CN.md                  # 中文说明（本文件）
├── CHANGELOG.md
├── LICENSE                          # MIT
├── skills.sh.json                   # skills.sh 分组元数据
├── assets/
│   └── multi-agent-droid-desk-icon-512.png   # 两个 README 顶部用的图标
├── dist/                            # 构建产物（已 gitignore）
├── scripts/
│   └── build_skillhub.py            # 校验 + 打包成可上传的 zip
├── .github/workflows/build.yml      # CI：PR 校验、main 打包、打 tag 发版
└── multi-agent-droid-desk/          # 技能本体 —— 发布的就是这个目录
    ├── SKILL.md                     # frontmatter + 给 agent 读的指令
    ├── _skillhub_meta.json          # 市场元数据（中英文描述、示例、标签）
    ├── assets/icon.png              # 512x512 列表图标
    ├── references/patterns.md       # 心跳循环、多设备分发、CI、排查
    └── scripts/desk.py              # 实现本体，仅标准库
```

`multi-agent-droid-desk/` 是可安装单元，外面的都是仓库脚手架。只有这个目录会进 zip，
且它的名字就是压缩包内第一层目录名。

## 发布

`scripts/build_skillhub.py` 是唯一的构建入口，本机和 CI 用法完全一致：

```bash
python scripts/build_skillhub.py --check-only    # 只校验
python scripts/build_skillhub.py                 # 校验并生成 dist/multi-agent-droid-desk.zip
python scripts/build_skillhub.py --tag v1.0.0    # 额外校验 tag 与版本一致
```

出现下列情况它会拒绝构建 —— 这些都会导致上传被拒、或在装好后行为异常：

| 检查项 | 为什么重要 |
|---|---|
| `description` 必须是单行 | SkillHub 逐行读取 frontmatter，折叠块（`>-`）会被存成字面量 `>-` |
| `description` 里不能有 `: ` | 平台能容忍，但会破坏严格的 YAML 解析器 |
| 必须有 `agent_created: true` | 缺了它 `skill_manage` 以后无法编辑这个技能 |
| 三处版本必须一致 | `SKILL.md`、`_skillhub_meta.json`、git tag 要对得上 |
| `source` 不能是 `marketplace` | 应用会**删除**那种声称 `marketplace` 却没有 `installedAt` 的已安装目录 |
| 图标是正方形 PNG，256–2048 px | 太小的图标在列表里会糊 |
| `SKILL.md` 里提到的每个打包路径都要真的打进去 | 悬空引用会让 agent 运行时报错 |
| `scripts/*.py` 能通过编译 | 否则语法错误会静默地一起发出去 |

构建完成后，它会重新打开 zip，按平台的方式再验一遍 —— `SKILL.md` 在可被发现的层级、
只有一个顶层目录、没有构建垃圾、frontmatter 完整 —— 然后打印 SHA-256。
构建是可复现的：同一个 commit 产出字节完全一致的 zip。

### 发布一个版本

```bash
git tag v1.0.0
git push origin v1.0.0
```

CI 会依次校验、构建、断言可复现、从 zip 内部对 `desk.py` 做冒烟测试，
然后把 `multi-agent-droid-desk.zip` 和对应的 `.sha256` 挂到 GitHub Release 上。
下载这个 zip，直接在 SkillHub 控制台上传即可 —— **不要先解压，也不要把解压出来的
文件夹重新打包**，否则会丢掉必需的 `multi-agent-droid-desk/SKILL.md` 根层级。

## 开发

```bash
python -m py_compile multi-agent-droid-desk/scripts/desk.py
python multi-agent-droid-desk/scripts/desk.py doctor
```

用 `python scripts/build_skillhub.py` 构建可上传的 zip —— 它检查了什么见[发布](#发布)一节。

## 许可证

MIT —— 见 [LICENSE](multi-agent-droid-desk/LICENSE)。
