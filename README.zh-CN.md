# Multi-Agent Android Desk

<img src="assets/multi-agent-droid-desk-icon-512.png" width="96" alt="Multi-Agent Android Desk 图标">

一个给 AI Agent 用的技能：多个 agent 通过 `adb` 抢同一批 Android 设备时，它来定先后——
一台设备一个工位，一次一份占用。

**中文** | [English](README.md)

## 它解决什么问题

两个 agent，一部手机。agent A 正点着走结账流程，agent B 在背后跑 `adb install`，
A 截回来的图就是错的界面。或者一个 tracer 在持有设备时挂掉，此后谁也用不了这台设备，
除非有人去拔线。

`adb` 本身没有「归属」这个概念。每个 agent 看到的都是同一份设备列表，都以为自己在独占。

## 它做了什么

这个技能把**登记簿放在设备上**——`/data/local/tmp/.multi-agent-droid-desk`——
于是任何能 `adb` 进去的 agent，无论在哪个 host 上，看到的都是同一份事实。
没有守护进程，没有数据库，也没有会各自漂移的 host 侧锁文件。

| 保证 | 怎么做到 |
|---|---|
| **排他互斥** | 设备上的 `mkdir` 是原子的 create-if-not-exists，恰好一个调用方成功 |
| **持有期间不被抢占** | 活着的占用不会被同伴回收；只有显式 `steal --force` 或 `maintain --force` 能打断，且两者都会写入事件日志 |
| **崩溃自愈** | 心跳 + TTL（默认 150 秒），死掉的 agent 的占用会被自动回收 |
| **公平排队** | 等待方登记优先级后带退避轮询；独占优先于并发，同优先级内先到先得 |
| **拔线与重启都不丢** | 登记簿是设备上的磁盘文件；闸门通过 `boot_id` 自我清除 |
| **破坏性操作有闸门** | `maintain` 先关门，再排空，最后才动手——顺序不会反 |
| **调用成本低** | 一条命令一行输出，靠退出码判断而不是解析文本 |

```console
$ desk.py list
127.0.0.1:21503          INTERACTIVE garen-5180          hb:2s   eta 5m      tap through checkout
emulator-5554            FREE      available

$ desk.py list
127.0.0.1:21503          SHARED    2 concurrent
    garen-21264 | background | install debug apk
    garen-25804 | shared     | read build props
```

**一个人干活也要取占用。**「一个 agent、一台设备」不是豁免场景，它就是常态，
也正是你在两波并行任务之间退回去的状态。你坐在自己的位置上，无法知道另一个 agent
是不是马上要在这台设备上开工；而一个你没取的占用，拦不住任何人。每条命令一行输出很便宜；
反过来，你的操作跑在别人装到一半的包上、还报回一个自信的错误结论，那就不便宜了。
只有完全不碰设备的工作可以跳过：gradle、git、改源码。

## 安装

### 给 AI Agent 的一键安装语句

复制下面这段话，粘贴给你的 agent。这段话与具体 agent 无关，只要求它克隆、复制、确认：

> 请帮我安装 Multi-Agent Android Desk 技能：克隆仓库
> https://github.com/Jayvinz/multi-agent-droid-desk ，把其中的 `skills/multi-agent-droid-desk/`
> 目录整个复制到本 Agent 加载用户级 `SKILL.md` 技能的目录（父目录不存在就创建）。
> 完成后确认安装路径下 SKILL.md 存在，并把路径告诉我。

### 手动安装

仓库根**不是**技能目录——技能本体在 `skills/multi-agent-droid-desk/` 子目录里，
因为仓库同时还要放 README、变更日志、构建脚本和许可证。先 clone，再把技能目录链接进
skills 目录：

```bash
git clone https://github.com/Jayvinz/multi-agent-droid-desk ~/src/multi-agent-droid-desk
ln -s ~/src/multi-agent-droid-desk/skills/multi-agent-droid-desk \
      ~/.workbuddy/skills/multi-agent-droid-desk
```

Windows 上没有软链权限时，改为直接复制目录：

```bash
git clone https://github.com/Jayvinz/multi-agent-droid-desk "$HOME/src/multi-agent-droid-desk"
cp -r "$HOME/src/multi-agent-droid-desk/skills/multi-agent-droid-desk" \
      "$HOME/.workbuddy/skills/multi-agent-droid-desk"
```

安装后 `SKILL.md` 必须恰好在一层目录下——
`~/.workbuddy/skills/multi-agent-droid-desk/SKILL.md`。如果把整个仓库而不是技能子目录复制进去，
它就变成两层，技能不会被发现。

只装技能包本身；`scripts/` 等仓库脚手架留在 clone 里，不进 skills 目录。

### GUI 安装（WorkBuddy）

用 WorkBuddy 的话，市场会把 clone 和链接这两步替你做完，三次点击即可：

<img src="assets/workbuddy-skill-install.png" width="720" alt="在 WorkBuddy 技能页安装：进入专家·技能·连接器，切到技能标签，搜索名称，然后点卡片上的 +">

1. 点击左侧栏的 **专家·技能·连接器**，再点上方的 **技能** 标签。
2. 在搜索框里输入 **Multi-Agent Android Desk**。
3. 点卡片右侧的 **`+`** 按钮。

这个界面有两处容易误读：

- **「推荐」标签默认选中，显示 0 条**——已上架的技能在旁边的 **SkillHub** 标签里，那个 `1` 才是它。
  没看到东西时先切标签，别急着认为技能不存在。
- `+` 在卡片右侧边缘，卡片标题本身不是按钮。

`2 次下载 / 0 人收藏` 是市场统计，不是健康度指标——刚发布的技能数字一定很低，跟能不能用无关。

装完执行下面的验证。GUI 装出来的文件和手动装放在同一位置（`SKILL.md` 在技能目录下一层），
所以 `doctor` 两种方式通用。

### 环境要求

`adb` 在 `PATH` 上（或设置了 `ANDROID_HOME` / `ANDROID_SDK_ROOT`），Python 3.8+。
无第三方依赖——实现只用标准库。

### 验证安装

确认本机与所有已连接设备都能承载登记簿。`doctor` 不带设备参数，它会检查全部：

```bash
python ~/.workbuddy/skills/multi-agent-droid-desk/scripts/desk.py doctor
```

然后对你的 agent 说：

> 现在谁占着 21503 那台设备？后面排了几个？

如果技能接上了，它会先查 `desk.py list` 再动设备。如果它直接上 `adb`，说明技能没被加载——
先确认 `SKILL.md` 在技能目录下一层，没有嵌套。

## 快速开始

```bash
DROID=~/.workbuddy/skills/multi-agent-droid-desk/scripts/desk.py   # 脚本路径；占用 id 是 --lease 后面的值

python "$DROID" list                                             # 谁占着什么
python "$DROID" acquire -d 21503 --mode interactive \
    --task "tap through checkout" --eta 300                      # 占用
python "$DROID" heartbeat -d 21503 --lease 163457-r4tqf          # 保持存活
python "$DROID" release   -d 21503 --lease 163457-r4tqf --outcome ok
```

或者用一个命令把占用包起来，这样永远不会泄漏：

```bash
python "$DROID" run -d 21503 --mode analysis --task "trace cold start" --eta 600 -- \
    adb -s 21503 logcat -d -t 200 > logcat.txt
```

## 用法

### 模式

| 模式 | 类别 | 默认优先级 | 用途 |
|---|---|---|---|
| `interactive` | 独占 | 80 | 点击、滑动、输入、看图判断 |
| `analysis` | 独占 | 60 | frida/objection、调试器、logcat 循环、逆向 |
| `exclusive` | 独占 | 60 | 你自己任何需要独占设备的活 |
| `background` | 并发 | 30 | install、push、pull、清数据、改设置 |
| `shared` | 并发 | 20 | 读一个属性或截一张图 |

独占会挡住一切。并发持有者之间并行，但要让位给独占任务。正是这一点让安装不会毁掉别人的
UI 走查，又不必把所有后台任务串成一条队。

`--eta` 是你的诚实估计，不是截止时间：它影响排队预期，超了会显示 `OVERDUE`，
让同伴决定要不要打断你。真正会撤销占用的是心跳断了（TTL），而不是估计超时。
任务很长？用 `heartbeat --extend 180` 续命，别让它死掉。

### 设备池

设备本身重要时，指名是对的。不重要时——比如「随便哪台手机跑一遍 UI 套件」——
池子会挑一台空闲的，只有全员占满才排队。

```bash
python "$DROID" pool add lab --match 21503 --match d7b5cbfe   # 每个项目配一次
python "$DROID" acquire --pool lab --mode interactive --task "checkout flow"
python "$DROID" pool list                                     # 成员与占用情况
```

选择顺序：

1. **本 agent 上次用的那台，若空闲**——池按 agent 记住亲和性，后续任务落在环境已准备好的设备上
2. **任一空闲成员**，最久未用的优先——可用性优先于亲和性
3. **全被占**——在整个池范围内排队，谁先空出来就用谁

`--sticky` 反过来，等自己那台而不是换一台（池上设 `--sticky-default` 可把这变成默认规则）。
`--match` 命中多台设备时会被拒绝，而不是悄悄扩成一堆：把调用方从未打算包含的设备发出去，
正是产生错误测试结论的原因。

池按工作目录划分、存在 host 上，因此设计上是单 host 的——两台机器各有一份索引。
设备级互斥不受影响：设备侧的 `mkdir` 锁仍然保证一台设备不会有两个人同时独占。

### 退出码

| 码 | 含义 | 该做什么 |
|---|---|---|
| `0` | 已持有 | 继续 |
| `4` | 忙 / 等待超时 | 先干 host 侧的活，加大 `--wait` 重试 |
| `5` | 你的占用没了 | 立刻停止操作设备，重新申请 |
| `6` | 维护中 | 等着，或者问谁在重启 |
| `7` | 设备不可达 | `wait-online`，然后用**同一个** id 重试 |

**退出码 7 不是退出码 5。** `7` 是连不上，占用大概率还在你手里。把它当成 `5`，
你会主动放弃一个仍然持有的占用，让设备一直锁到 TTL 过期。

### 重启与关机

重启会摧毁每一个 agent 的会话，所以它有自己的原语：

```bash
python "$DROID" maintain -d 21503 --kind reboot --reason "kernel params" --wait 180
```

它先关门（新的申请拿到退出码 6），通知持有者收尾，等排空之后才动手。如果 `--wait` 内没排空，
**什么都不会发生**，门重新打开（退出码 4）——取消一次重启很便宜，在 tracer 还跑着的时候重启不便宜。
`--force` 会打断持有者，只在对方彻底卡死时用。

`--hold` 排空后保持关门，让你自己执行操作，然后 `maintain --cancel --lease <id>` 重新开门。
其他 `--kind`：`shutdown`、`recovery`、`bootloader`、`remount`、`wipe`、`custom`（配 `--command`）。

### 抢救卡死的设备

```bash
python "$DROID" list                    # FREE / STALE / <mode> / SHARED / CLOSED
python "$DROID" status -d 21503         # --json 给出 {owner,readers,queue,maintenance}
```

`STALE` 表示持有者停止心跳了，下一次 `acquire` 会自动回收，无需干预。
`steal --force` 是给**活着但卡死**的持有者用的，它会打断对方并留下日志。
绝不要手改登记簿里的文件：用 `release` / `steal` / `gc` / `maintain --cancel`。

## 实现原理

### 两处存储，各自装一种事实

决定*此刻谁占着什么*的登记簿放在**设备上**，这样各个 host 不可能对它产生分歧。
host 侧索引——池定义与 agent 亲和性——就是普通的用户级应用状态，放在平台自己的位置：

| 平台 | 路径 |
|---|---|
| Windows | `%LOCALAPPDATA%\multi-agent-droid-desk` |
| Linux / macOS | `$XDG_STATE_HOME/multi-agent-droid-desk`（默认 `~/.local/state/...`） |

它刻意**不**放在任何一个 agent 的配置树里，因为这个索引要被多个可能来自不同厂商的 agent 共用。
多台 host 需要指向同一份索引时，用 `MULTI_AGENT_DROID_DESK_STATE` 覆盖。
`desk.py env` 会打印两个路径，以及 state 路径的来源。

### agent 身份

agent 需要一个稳定的 id，否则登记簿分不清「同一个 agent 的下一次调用」和「另一个 agent」。
解析顺序：`LEASE_AGENT`（显式）→ 宿主的 session id（会话期间稳定）→ `cwd` + 用户。
CI 里请把 `LEASE_AGENT` 设成有意义的标识——`ci-$CI_JOB_ID`，或者多 worktree 场景下的
`feat-login/$(git branch --show-current)`——这样看 `list` 的人知道该找谁。

### 命令速查

17 个子命令。`desk.py --help` 列出全部，`desk.py <cmd> --help` 给出每个的详细说明。

| 命令 | 用途 |
|---|---|
| `env` | adb 路径、agent id、登记簿与 state 路径、设备列表 |
| `list` / `status` | 占用与排队情况，全部设备或指定一台 |
| `acquire` / `release` | 取得 / 归还设备（可指名，也可 `--pool`） |
| `run` | 取得 → 执行 host 命令 → 归还，不会泄漏 |
| `heartbeat` | 证明自己活着；`--extend` 延长截止时间 |
| `steal` / `cancel` | 从卡死的持有者手上接管 / 退出队列 |
| `wait-online` | 阻塞等待设备回来，可跨拔线与重启 |
| `maintain` / `maintenance` | 关门、排空、再重启 / 查看闸门状态 |
| `pool add\|list\|remove\|prune` | 定义与查看 any-of 设备组 |
| `gc` / `log` / `watch` / `doctor` | 清理、事件历史、实时看板、诊断 |

`run --json` 在工作结束后只在 stdout 打一个汇总对象
（`{ok, lease, device, held_sec, outcome, rc}`），被包命令的输出转到 stderr，
解析器不会看到它。那个 `rc` 还能区分「没抢到设备」和「命令本身返回 4」——
否则两者都表现为退出码 4。

更多配方——心跳循环、多设备分发、CI、排查决策表——见
[`references/patterns.md`](skills/multi-agent-droid-desk/references/patterns.md)，技能按需加载。

## 开发

```bash
python -m py_compile skills/multi-agent-droid-desk/scripts/desk.py
python skills/multi-agent-droid-desk/scripts/desk.py doctor
```

`scripts/build_skillhub.py` 是唯一的构建入口，本机和 CI 用法完全一致：

```bash
python scripts/build_skillhub.py --check-only    # 只校验
python scripts/build_skillhub.py                 # 校验 + 生成 dist/multi-agent-droid-desk.zip
python scripts/build_skillhub.py --tag v1.6.0    # 同时强制 tag 与版本号一致
```

会被拒绝构建的情况，都是「上架会被打回」或「装上去会出问题」的：

| 校验项 | 为什么重要 |
|---|---|
| `display_name`、`description_zh`、`description_en`、`author` 齐全 | 缺了这些，列表卡片会退回拉丁 slug，也不显示本地化简介 |
| `description` 必须是单行 | SkillHub 逐行读 frontmatter，折叠块（`>-`）会被原样存成字符串 `>-` |
| `description` 里不能有 `: ` | 会让严格的 YAML 解析器报错，虽然平台本身容错 |
| 必须有 `agent_created: true` | 没有它，`skill_manage` 之后无法编辑这个技能 |
| 版本号一致 | `SKILL.md`、`_skillhub_meta.json` 与 git tag 必须对齐 |
| `source` 不能是 `marketplace` | 应用会**删除** meta 声称 `marketplace` 却没有 `installedAt` 的已安装目录 |
| 图标是方形 PNG，256–2048 px | 图标过小在列表里会显示异常 |
| `SKILL.md` 里引用的每个路径都要在包里 | 悬空引用会让 agent 运行时出错 |
| `scripts/*.py` 能通过编译 | 否则语法错误会静默发出去 |

之后它会重新打开 zip，按平台的方式再验一遍——`SKILL.md` 在可发现的深度、只有一个顶层目录、
没有构建垃圾、frontmatter 完好——并打印 SHA-256。构建可复现：同一个 commit 产出逐字节相同的 zip。

### 发版

```bash
git tag v1.6.0
git push origin v1.6.0
```

CI 会校验、构建、断言可复现、从 zip 内冒烟测试 `desk.py`，然后把
`multi-agent-droid-desk.zip` 和 `.sha256` 挂到 GitHub Release。下载那个 zip，
在 SkillHub 控制台**原样上传**——**不要先解压，也不要把解压出来的目录重新打包**，
否则必需的 `multi-agent-droid-desk/SKILL.md` 根布局就丢了。

版本历史、命名与术语的决策过程见 [CHANGELOG.md](CHANGELOG.md)。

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
│   ├── build_skillhub.py            # 校验 + 打包成可上传的 zip
│   └── rebuild_skill_cache.py       # 重建宿主端的技能列表缓存
├── .github/workflows/build.yml      # CI：PR 校验、main 打包、打 tag 发版
└── skills/
    └── multi-agent-droid-desk/      # 技能本体 —— 发布的就是这个目录
        ├── SKILL.md                 # frontmatter + 给 agent 读的指令
        ├── _skillhub_meta.json      # 市场元数据（本地化描述、示例、标签）
        ├── assets/icon.png          # 512x512 列表图标
        ├── references/patterns.md   # 心跳循环、多设备分发、CI、排查
        └── scripts/desk.py          # 实现本体，仅标准库
```

一个仓库在 `skills/<name>/` 下放一个技能包，与本账号发布的另一个技能保持同一套 `skills/`
惯例。这个目录名必须和 frontmatter 里的 `name` 一致，因为宿主是按目录名定位技能的。

`skills/multi-agent-droid-desk/` 是可安装单元，外面的都是仓库脚手架。只有这个目录会进 zip，
且它的名字就是压缩包内第一层目录名。

## 许可证

MIT，见 [LICENSE](LICENSE)。
