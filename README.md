# 自动批改学习通作业

取作答 → 视觉模型判分 → 逐人写分 → 回读对账。**当前只实现只读部分**，写分尚未实现。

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

3. Python 3.12，需要 `pymupdf`、`Pillow`。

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
  "model_name": "qwen3.8-max",
  "model_api_key": ""
}
```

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

## 隐私边界

- 学生姓名、学号、作答、成绩只在本地处理，不进 git、不进议题。
- 本仓库**不做**「去身份后外发」：裁掉页首姓名学号不构成去身份，手写作答仍属敏感个人信息。
  把作答发给外部模型必须由用户明确授权。
- `bsk evaluate` 只用于只读数据抓取，不用于点击提交。

## 目录

```
src/xzp/
  config.py    配置读取（含 BOM 容错）
  browser.py   bsk CLI 封装（会话、标签页、HTML 落盘）
  lms.py       页面解析与只读取数、附件下载
  pdf.py       PDF 逐页渲染
  rubric.py    评分细则的可执行版本与 75–98 映射
  grading.py   视觉模型调用与结构化输出解析
tests/         离线单测
scripts/       手工验证脚本
```
