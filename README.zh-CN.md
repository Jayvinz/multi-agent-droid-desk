# 多机工位（Multi-Droid Desk）

**中文** | [English](README.md)

多个 agent 通过 `adb` 共享 Android 设备时的仲裁机制——一台设备一个工位，一次占用一张租约。

一台机器、两个 agent、一部手机：agent A 正在点着走结账流程，agent B 在背后跑 `adb install`，
截回来的图就是错的界面。或者一个 tracer 在持有设备时挂掉，此后谁也用不了这台设备，
除非拔线。

名字就是适用范围：**multi** 多个 agent、**droid** 安卓设备、**desk** 共享的工位。
*lease* 是机制——一张写明“你现在坐在这个工位上”的凭据。

这个 skill 把**租约登记簿放在设备本身上**（`/data/local/tmp/.multi-droid-desk`），
于是任何一个能用 `adb` 连进来的 agent，在任意主机上看到的都是同一份真相。
不需要守护进程，不需要数据库，也没有会各自漂移的 host 侧锁文件。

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
| 崩溃自愈 | 心跳 + TTL（默认 150 秒）；死掉的 agent 的租约会被自动回收 |
| 公平排队 | 等待者登记优先级后带退避轮询；独占优先于并发，同优先级先到先得 |
| 摧毁会话的操作要过闸门 | `maintain` **先关入口**再排空，最后才重启 —— 顺序绝不反过来 |
| 拔线与重启都不丢 | 登记簿在设备磁盘上；屏障靠 `boot_id` 自动清除 |
| 调用开销低 | 一条命令一行输出，用退出码而不是解析文本 |

## 安装

仓库根**不是**技能目录 —— 技能本体在 `multi-droid-desk/` 子目录里，
因为仓库同时还要放 README、变更日志和许可证。先 clone，再把技能目录链接进 skills 目录：

```bash
git clone https://github.com/Jayvinz/multi-droid-desk ~/src/multi-droid-desk
ln -s ~/src/multi-droid-desk/multi-droid-desk \
      ~/.workbuddy/skills/multi-droid-desk
```

Windows 上没有软链权限时，改为直接复制目录：

```bash
git clone https://github.com/Jayvinz/multi-droid-desk "$HOME/src/multi-droid-desk"
cp -r "$HOME/src/multi-droid-desk/multi-droid-desk" \
      "$HOME/.workbuddy/skills/multi-droid-desk"
```

安装后 `SKILL.md` 必须恰好在一层目录下 ——
`~/.workbuddy/skills/multi-droid-desk/SKILL.md`。如果嵌套成了
`multi-droid-desk/multi-droid-desk/`，技能不会被发现。

### 从 `android-device-lease` 升级（1.1.0 之前）

1.1.0 改了名字，并把设备端登记簿从 `/data/local/tmp/.android-agent-lease` 移到
`/data/local/tmp/.multi-droid-desk`。原因是旧名只说了「租约」这一个机制，
没表达排队、崩溃回收和维护闸门。每台设备上要做两件事：

```bash
# 1. 删掉旧副本，避免两个技能同时响应
rm -rf ~/.workbuddy/skills/android-device-lease

# 2. 清掉旧版 agent 可能遗留的租约，再复查
adb -s <serial> shell rm -rf /data/local/tmp/.android-agent-lease
python ~/.workbuddy/skills/multi-droid-desk/scripts/desk.py doctor
```

如果旧登记簿里还压着活跃租约，`doctor` 会给出警告，不会让设备悄悄带着一个看不见的
持有者卡在那里。它**不会**自动迁移或删除旧目录 —— 静默接管会让两套路径约定同时抢同一台设备。

依赖：`adb` 在 `PATH` 上（或设置了 `ANDROID_HOME`/`ANDROID_SDK_ROOT`），Python 3.8+。
无第三方依赖。

验证本机与所有已连接设备都能承载登记簿（不带设备参数 —— 它会检查全部）：

```bash
python ~/.workbuddy/skills/multi-droid-desk/scripts/desk.py doctor
```

## 快速开始

```bash
LEASE=~/.workbuddy/skills/multi-droid-desk/scripts/desk.py

python "$LEASE" list                                            # 谁占着什么
python "$LEASE" acquire -d 21503 --mode interactive \
    --task "tap through checkout" --eta 300                     # 占用
python "$LEASE" heartbeat -d 21503 --lease L-abc123             # 保持存活
python "$LEASE" release   -d 21503 --lease L-abc123 --outcome ok
```

或者用一个命令把租约包起来，这样永远不会泄漏：

```bash
python "$LEASE" run -d 21503 --mode analysis --task "trace cold start" --eta 600 -- \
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

独占会挡住所有人。并发持有者可以并行，但要让路给独占任务。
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
设备级互斥不受影响 —— 设备端 `mkdir` 锁依然保证同一台设备不会有两个独占持有者。

## 退出码

| 码 | 含义 | 该怎么做 |
|---|---|---|
| `0` | 已持有 | 继续 |
| `4` | 忙 / 超时 | 先做 host 侧的事，用更大的 `--wait` 重试 |
| `5` | 你的租约没了 | 立刻停止操作设备，重新获取 |
| `6` | 维护中 | 等待，或问是谁在重启 |
| `7` | 设备离线 | `wait-online`，然后用**同一个**租约重试 |

退出码 7 不是 5。`7` 表示连不上 —— 你的租约大概率还在你手上。

## 重启与关机

重启会摧毁每个 agent 的会话，所以它有自己的原语：

```bash
python "$LEASE" maintain -d 21503 --kind reboot --reason "kernel params" --wait 180
```

它先关入口（新请求拿到退出码 6），请持有者收尾，等他们排空后才动手。
如果在 `--wait` 内没排空，**什么都不会发生**，入口重新打开。
`--force` 会打断持有者；只对卡死的 agent 使用。

## 仓库结构

```
multi-droid-desk/            # 技能包本体 —— 发布的就是这个目录
├── SKILL.md                     # frontmatter + 给 agent 的指令
├── _skillhub_meta.json          # 市场元数据（中英文描述、示例、标签）
├── assets/icon.png              # 512x512 列表图标
├── references/patterns.md       # 心跳循环、多设备分派、CI、排查
└── scripts/desk.py             # 实现，仅标准库
scripts/build_skillhub.py        # 校验并构建可上传的 zip
.github/workflows/build.yml      # CI：PR 校验、main 构建、打 tag 发布
```

## 发布

`scripts/build_skillhub.py` 是唯一的构建入口，本机和 CI 用法完全一致：

```bash
python scripts/build_skillhub.py --check-only    # 只校验
python scripts/build_skillhub.py                 # 校验并生成 dist/multi-droid-desk.zip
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
然后把 `multi-droid-desk.zip` 和对应的 `.sha256` 挂到 GitHub Release 上。
下载这个 zip，直接在 SkillHub 控制台上传即可 —— **不要先解压，也不要把解压出来的
文件夹重新打包**，否则会丢掉必需的 `multi-droid-desk/SKILL.md` 根层级。

## 开发

```bash
python -m py_compile multi-droid-desk/scripts/desk.py
python multi-droid-desk/scripts/desk.py doctor
```

用 `python scripts/build_skillhub.py` 构建可上传的 zip —— 它检查了什么见[发布](#发布)一节。

## 许可证

MIT —— 见 [LICENSE](multi-droid-desk/LICENSE)。
