# android-device-lease

**中文** | [English](README.md)

多个 agent 通过 `adb` 共享 Android 设备时的仲裁机制。

一台机器、两个 agent、一部手机：agent A 正在点着走结账流程，agent B 在背后跑 `adb install`，
截回来的图就是错的界面。或者一个 tracer 在持有设备时挂掉，此后谁也用不了这台设备，
除非拔线。

这个 skill 把**租约登记簿放在设备本身上**（`/data/local/tmp/.android-agent-lease`），
于是任何一个能用 `adb` 连进来的 agent，在任意主机上看到的都是同一份真相。
不需要守护进程，不需要数据库，也没有会各自漂移的 host 侧锁文件。

```
$ python scripts/lease.py list
127.0.0.1:21503          INTERACTIVE garen-5180           hb:2s      eta 5m         tap through checkout
emulator-5554            FREE      available

$ python scripts/lease.py list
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

仓库根**不是**技能目录 —— 技能本体在 `android-device-lease/` 子目录里，
因为仓库同时还要放 README、变更日志和许可证。先 clone，再把技能目录链接进 skills 目录：

```bash
git clone https://github.com/Jayvinz/android-device-lease ~/src/android-device-lease
ln -s ~/src/android-device-lease/android-device-lease \
      ~/.workbuddy/skills/android-device-lease
```

Windows 上没有软链权限时，改为直接复制目录：

```bash
git clone https://github.com/Jayvinz/android-device-lease "$HOME/src/android-device-lease"
cp -r "$HOME/src/android-device-lease/android-device-lease" \
      "$HOME/.workbuddy/skills/android-device-lease"
```

安装后 `SKILL.md` 必须恰好在一层目录下 ——
`~/.workbuddy/skills/android-device-lease/SKILL.md`。如果嵌套成了
`android-device-lease/android-device-lease/`，技能不会被发现。

依赖：`adb` 在 `PATH` 上（或设置了 `ANDROID_HOME`/`ANDROID_SDK_ROOT`），Python 3.8+。
无第三方依赖。

验证本机与所有已连接设备都能承载登记簿（不带设备参数 —— 它会检查全部）：

```bash
python ~/.workbuddy/skills/android-device-lease/scripts/lease.py doctor
```

## 快速开始

```bash
LEASE=~/.workbuddy/skills/android-device-lease/scripts/lease.py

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
android-device-lease/            # 技能包本体 —— 发布的就是这个目录
├── SKILL.md                     # frontmatter + 给 agent 的指令
├── _skillhub_meta.json          # 市场元数据（中英文描述、示例、标签）
├── assets/icon.png              # 512x512 列表图标
├── references/patterns.md       # 心跳循环、多设备分派、CI、排查
└── scripts/lease.py             # 实现，仅标准库
```

## 开发

```bash
python -m py_compile android-device-lease/scripts/lease.py
python android-device-lease/scripts/lease.py doctor
```

打包发布到 SkillHub：

```bash
# 把路径换成你机器上 skill-creator 的实际位置。
python "$SKILL_CREATOR/scripts/package_skill.py" android-device-lease ./dist
```

## 许可证

MIT —— 见 [LICENSE](android-device-lease/LICENSE)。
