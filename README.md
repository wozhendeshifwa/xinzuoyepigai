# 自动批改学习通作业

取作答 → 视觉模型判分 → 逐人写分 → 回读对账。用户已授权本课程除「综合作业」外所有作业按现有合理流程批改；缺细则时先依据教师侧题目与答案制定专用细则，再处理。真实写入仍须逐份回读与异常熔断（见 [ADR-0005](docs/adr/0005-authorization-gate-for-real-writes.md)）。

- 术语：[GLOSSARY.md](GLOSSARY.md)
- 架构决策：[docs/adr/](docs/adr/)
- 取数路线证据：[docs/research/browser-read-route-2026-12-11.md](docs/research/browser-read-route-2026-12-11.md)
- 写分入口研究：[docs/research/issue-4-write-path-2026-12-11.md](docs/research/issue-4-write-path-2026-12-11.md)
- 评分细则：[docs/scoring/ch5-hw2-rubric.md](docs/scoring/ch5-hw2-rubric.md)

## 前置

1. Chrome 已安装 browser-skill 扩展，并以**教师账号登录学习通**。
2. `bsk` daemon 常驻。本机 Job Object 不允许脱离父进程，因此不能自动后台启动：

   ```powershell
   bsk daemon start --foreground      # 单独开一个常驻终端
   ```

   客户端命令建议设 `BSK_AUTO_START=0`，避免误触自动启动失败。

3. Python 3.12，需要 `pymupdf`、`Pillow`、`openpyxl`（回读成绩表用）。

   本机推荐直接用 DSH 自带的解释器，它已装齐依赖：

   ```powershell
   $py = "<DSH 安装目录>\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
   & $py -m unittest discover -s tests -v
   ```

   用系统 `python` 时若跑 `tests/test_write_path.py` 报 `ModuleNotFoundError: openpyxl`，是缺依赖，不是测试失败。

## 配置

复制示例并填入真实值：

```powershell
Copy-Item config\config.local.example.json config.local.json
```

```json
{
  "course_id": "…",
  "clazz_id": "…",
  "cpi": "…",
  "work_dir": "work.local",
  "model_name": "qwen3.7-plus",
  "model_api_key": "",
  "egress_allowlist": []
}
```

`egress_allowlist` 是**外发白名单**：只有落在这些目录里的图片才允许发给外部模型，空数组表示一张都不发（默认，失败关闭）。显式添加目录只代表「允许这个目录里的图发出去」，不代表学生作答已获外发授权——真实作答能否外发仍须用户明确写出范围（见 [ADR-0006](docs/adr/0006-egress-allowlist.md)）。

`config.local.json` 与 `work.local/` 都已在 `.gitignore` 里；**不要提交**。

## 测试

全部离线，不依赖网络与浏览器：

```powershell
python -m unittest discover -s tests -v
```

## 只读冒烟验证

```powershell
$env:BSK_AUTO_START = "0"
python scripts\smoke_read.py <workId>
```

它只做四件事：解析名单 → 找到一位带附件的作答 → 查 `ananas/status` → 下载并校验 PDF。
**不填分、不提交、不写平台**。输出只有聚合计数与 PDF 元数据，不打印姓名学号。

## 写分（默认 dry-run，不联网）

`src/xzp/write.py` 实现了写分的**构造与判定**，但默认**不发任何请求**。

```python
from xzp import write

plan = write.plan_writes(work_id, [("学号", "answerId", 88)])
results = write.execute(
    plan,
    request_for=lambda stu, ans, score: write.parse_review_form(
        html, work_id=work_id, answer_id=ans, score=score),
    dry_run=True,          # 默认；只打印将要写什么
)
```

真实写入要同时满足三件事，缺一不可：

1. `dry_run=False`；
2. 显式注入 `transport(request) -> (status_code, body)`，即由调用方决定怎么发；
3. 显式注入 `readback() -> {学号: ReadbackRow}`，即由调用方负责导出成绩表。

第二条和第三条故意做成必须注入：本模块不内置任何连平台的传输，也不允许「写完不回读」。

判定与处置（详见 `docs/research/issue-4-write-path-2026-12-11.md`）：

| 情形 | 判定 | 处置 |
| --- | --- | --- |
| HTTP 200 + JSON `status:true` | 初步成功 | 仍须回读一致才算成功 |
| HTTP 200 + 登录页 HTML | 失败（会话失效） | 中止整批，重新登录 |
| JSON `status:false` | 失败（业务拒绝） | 记 `msg`，不重试 |
| HTTP 403 | 失败 | 不重试 |
| 超时/连接中断 | 未知 | **先回读**；一致则记成功，否则异常，不盲重发 |
| 回读缺行 / 未批 / 数值不等 | 失败 | 三种原因分开记录 |

间隔默认串行、每人之间 ≥5 秒，连续 3 份失败即中止整批（ADR-0002）。**这些是依不可逆风险拍的保守值，不是平台实测的安全频率。**

进度按「作答 + 提交版本」落 `work_dir/state/<workId>.json`（`src/xzp/state.py`），重启后已确认的跳过、版本变化作废旧结论；状态文件损坏即停机，不猜。`execute()` 支持注入 `max_consecutive_failures` 调整熔断阈值。

给 `execute()` 注入 `state=BatchState(work_dir, work_id)` 后，状态门槛与整批中止判据（ADR-0002）生效：同版本**已确认或异常**都跳过且不发请求（异常交人，不自动重试写分）；成功后落 `CONFIRMED`、失败落 `EXCEPTION`。提交版本变化且旧版已写过、HTTP 200 登录页（会话失效）、回读整表缺行、状态落盘失败，以及连续 3 份失败熔断，均抛 `BatchAborted`（`reason` 说明原因，`results` 带中止前结果及触发项），调用方应把它写进异常清单。`dry_run=True` 时完全不碰状态文件。`summarise()` 把跳过单列，不会把已确认的跳过误报成失败。

注：ADR-0002 的「整批结束再回读一次」尚未落在 `execute()` 里；实际写分入口须在逐份回读之外补做整批对账。

## 只读试运行

```powershell
$env:BSK_AUTO_START = "0"
python scripts\trial_ingest.py <workId> [人数]
python scripts\trial_grade.py <manifest.json> --no-grade   # 只渲染，不判分
```

`trial_ingest.py` 只做取数 + 下载 + 渲染，产出 `manifest.json`。
它与 `run_batch.py --no-grade`、`watch.py` 共用同一份单人取数逻辑；
试运行入口仍按成功取到的份数限制处理量。
`trial_grade.py` 默认会调用视觉模型；本课程范围内的学生作答外发授权已由用户给出，
其他课程未获授权时用 `--no-grade`。两者都不写平台，产出落在 `work_dir/`（已 gitignore）。

`trial_grade.py` 默认对每份作答判 **2 轮**（`--runs N` 可调，轮次下限见
`report.MIN_STABILITY_RUNS`），口径是 **`two_round_avg`**（ADR-0007）：

- 两轮最终分差 **≤ 5 分取平均**；
- 分差 **> 5 分时以权威模型 `qwen3.7-plus` 那一轮为准**；
- 逐点档位不一致**不再阻止写分**，只作为 `minority` 留痕；仍然阻止写分的只有结构性问题
  （轮次不足、漏得分点、输出不可解析）。

`unanimous`（逐点全一致）与 `majority`（2/3 多数，逐点重算分数）保留为更严格的备选口径，
`--consistency` 可切换；两者都要求 3 轮才有意义。

报告与异常清单由 `src/xzp/report.py` 生成：报告只含平台 `answerId`、分数与把握度，
不含姓名学号；异常清单逐条给出「要去平台做什么」。按 ADR-0003，清单落
`work_dir/exceptions/<workId>/<时间戳>.{md,json}`（每轮一份不覆盖），人就地改 JSON 里的
`handled: true` 标记已处理；提交版本变化会无视 `handled` 重新处理。

## 隐私边界

- 学生姓名、学号、作答、成绩只在本地处理，不进 git、不进议题。
- 发给外部模型的图片默认**一张也发不出去**：`grading.call_model()` 先查 `egress_allowlist`，越界或没配就失败关闭（ADR-0006）。
- 本仓库**不做**「去身份后外发」：裁掉页首姓名学号不构成去身份，手写作答仍属敏感个人信息。
  把作答发给外部模型必须由用户明确授权；本课程除「综合作业」外的作业已有此授权。
- 页面读取走已登录的浏览器会话；写分只通过批阅页原生提交按钮执行。

## 目录

```
src/xzp/
  config.py    配置读取（含 BOM 容错）
  browser.py   bsk CLI 封装（会话、标签页、HTML 落盘）
  lms.py       页面解析与只读取数、附件下载
  ingest.py    单份作答下载、渲染与取数记录
  pdf.py       PDF 逐页渲染
  rubric.py    评分细则的可执行版本与 75–98 映射
  grading.py   视觉模型调用与结构化输出解析
  write.py     写分请求构造、成败判定、回读对账（默认 dry-run）
  report.py    试运行报告、异常清单与持久化
  state.py     处理状态落盘：断点恢复与版本去重
tests/         离线单测
scripts/       手工验证脚本
```
