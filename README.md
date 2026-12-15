# 文献研撰 Harness 赛第一期 — 参赛方案

自研 Python 标准库 Harness（无第三方依赖），基础镜像
`registry.dp.tech/dptech/ubuntu:ubuntu24.04-py3.12`。

## 方案与改动

`build/harness.py` 流程：

1. 读 `--task instruction.md` 与同级 `messages.json`（完整历史、原角色原顺序），
   只回答最后一条 user；列出同级 `materials/` 文件名。
2. 检索规划：模型先拆子问题并生成 2–4 条英文检索式（JSON）。
3. 文献检索：Crossref + OpenAlex 公开 API（免 key，失败不中断、记入轨迹），
   去重后最多 8 篇，含作者/题名/出处/年份/DOI 链接与摘要片段。
4. 成稿：系统约束统一引用格式——需引用句末尾标点前 `[n]`、按首次引用编号、
   文末 `## 参考文献` 每行 `[n] 作者. 题名. 出处, 年份, 链接.`；
   只准引用已检索来源，来源不足须明说、禁止编造。
5. 引用覆盖自检：统计需引用句覆盖率、引用与参考文献对应、参考文献行格式；
   覆盖率 <85% 或格式不合格时自动让模型重写修复（最多 2 轮）。
6. 失败重试：模型调用对 408/429/5xx 与网络错误指数退避重试 3 次；
   最终失败写明错误、非零退出，仍落轨迹。
7. 产物：`/app/outputs/answer.txt`（Markdown 报告）与
   `/app/outputs/trajectory.json`（ATIF 风格：多轮历史逐条保留原文，
   历史 assistant 记 `source=agent, is_copied_context=true`，含规划/检索/
   自检工具记录、模型用量、耗时、answer SHA256；最后一条新 agent 消息与
   answer.txt 逐字一致）。
8. 模型经环境变量 `BASE_URL`/`API_KEY`（OpenAI 兼容）调用，模型名由
   `--model-name` 传入；密钥不写入文件、轨迹或日志。

## 构建与启动

```bash
# 在 submission/ 目录下（构建上下文含 build/）
docker build -t registry.dp.tech/<team>/scimaster-harness:latest .
docker push registry.dp.tech/<team>/scimaster-harness:latest
# 推送后把 image.json 的 image 改为带 @sha256:<digest> 的最终引用，
# --model-name 改为实际授权模型名。
/opt/harness/run.sh --task /input/<task-id>/instruction.md --model-name <实际模型名>
```

## 自测结果（2026-12-15，本机）

`python3 tests/selftest.py`（本地 mock OpenAI 兼容服务 + 假输入，检索关闭）：

- PASS single-turn：coverage=1.0，answer/trajectory 生成，末条 agent 消息与 answer 一致
- PASS multi-turn：coverage=1.0，历史逐条保留、`is_copied_context=true`
- PASS dry（`--dry` 离线模式）：coverage=1.0
- PASS image.json / memo.json 可解析
- ALL SELF-TESTS PASSED

未跑开发集题目（开发集需主办方授权下载，本机未取得）。

## 已知限制（提交前必须处理）

- **镜像未构建、未推送**：本机无 docker，`image.json` 的 image 为占位
  `TODO-not-yet-pushed`，无 digest；正式提交前须在有 docker 的环境构建推送，
  并回填 digest 与实际模型名。不要把占位值当正式提交。
- 检索仅 Crossref/OpenAlex 公开元数据与摘要，无全文阅读、无官网/数据库补充；
  评测环境若无外网，检索为空，回答将标注证据不足（引用覆盖可能受影响）。
- 引用覆盖自检为启发式分句统计，与主办方判定口径可能不同。
- 题目要求实物文件（图表/文档等）时当前只产文字报告，未生成
  `/app/outputs/artifacts/` 附件。
- 未用真实模型网关与开发题验证科学质量；mock 自测只证明接口与产物格式可用。
