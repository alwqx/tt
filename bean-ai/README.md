# bean-ai

用**本机 Ollama** 把银行卡、信用卡等导出的 CSV 账单整理成 beancount v3 草稿：

- 解析：通用 CSV importer（兼容 `beangulp`），列映射写在 YAML 里；
- 分类：**规则优先**（同一商户历史上一直记到同一科目，直接命中，不调用模型）→ 其余交易用嵌入检索出最相似的历史交易作为示例，交给本地模型分类；
- 输出：`.bean` 草稿，低置信度的交易标 `!`，并与账本合并做 `bean-check` 校验；
- 评测：用账本最近 N 周已记好的交易回测准确率。

## 隐私设计

- **零外网**：只调用 Ollama 的 `/api/embed` 和 `/api/chat`。`ollama.host` 必须解析到 localhost 或局域网地址，否则直接报错；HTTP 请求忽略 `HTTP_PROXY` 等代理环境变量；代码里没有任何云端 LLM SDK。
- **数据只在本机**：账本、索引（`index_dir`）、草稿和评测明细都只写到你本机磁盘。`eval` 在终端只打印汇总指标，逐笔明细写到本地 CSV。
- 本目录里的 `tests/fixtures/` 是**编造的假数据**。

## 安装

需要 [uv](https://docs.astral.sh/uv/) 和本机或局域网里运行的 Ollama。

```bash
git clone git@github.com:alwqx/tt.git && cd tt/bean-ai
uv sync
ollama pull bge-m3            # 嵌入模型（中英混合效果好）；没有会退回 nomic-embed-text
ollama pull qwen3.6:27b       # 或在配置里换成你已有的模型
uv run bean-ai --help
```

## 在本机对真实账本运行

1. **写配置**：复制 `examples/bean-ai.example.yaml` 到账本仓库**之外**（例如 `~/.config/bean-ai/bean-ai.yaml`），填 `ledger` 路径；按你的 CSV 表头写 `sources`。科目不需要手填，工具从账本的 `open` 指令读取。

2. **建索引**：解析账本、从 `open` 读取合法科目、为历史交易的“商户 | 备注”生成向量。账本更新后重跑即可，已嵌入过的文本会复用缓存。

   ```bash
   uv run bean-ai -c ~/.config/bean-ai/bean-ai.yaml index
   ```

3. **导入一周账单**：

   ```bash
   uv run bean-ai -c ~/.config/bean-ai/bean-ai.yaml import -s cmb_credit ~/Downloads/cmb-2026-12.csv -o ~/ledger/import/2026-W49-cmb.draft.bean
   ```

   终端会显示规则命中、模型分类、兜底的笔数，以及 `bean-check` 结果。打开草稿，重点看 `!` 标记的交易（每笔上方有 `; bean-ai: llm confidence=0.62` 注释），改好后把 `!` 改成 `*`，再 `include` 进账本或粘贴到对应文件。之后重跑 `index`，你的修改就会成为下次的规则和示例。

   - `--no-llm`：只用规则 + 最近邻兜底，不调用模型；
   - `--model gpt-oss:20b`：临时换模型；
   - 单独校验草稿：`uv run bean-ai -c ... check <draft.bean>`。

4. **评测**：取账本最近 N 周的已记交易，抹掉科目后只用这之前的历史重新分类：

   ```bash
   uv run bean-ai -c ~/.config/bean-ai/bean-ai.yaml eval --weeks 4
   uv run bean-ai -c ~/.config/bean-ai/bean-ai.yaml eval --weeks 4 --no-rules --model qwen3.6:27b   # 只看模型本身
   ```

   终端只输出准确率、规则命中率、低置信度比例、耗时；逐笔明细写到 `index_dir/eval-*.csv`（或 `--details` 指定的路径）。建议先拿 2–3 个模型各跑一遍再定默认模型。

## 分类细节

| 步骤 | 说明 |
|---|---|
| 规则 | 商户名（忽略大小写和空格；没有商户名时用备注）在历史中出现 ≥ `rule_min_count` 次，且记到同一科目的比例 ≥ `rule_min_ratio`，直接命中，置信度 1.0 |
| 检索 | 用嵌入模型找出最相似的 `top_k` 条历史文本，附上当时记到的科目和次数，作为 few-shot |
| 模型 | `temperature: 0`、`think: false`、`num_ctx ≥ 8192`；`format` 传 JSON Schema，`account` 枚举限定为账本中已开户且未关闭的科目（排除来源账户本身） |
| 校验 | 丢弃 id 不对、科目不在列表里、置信度非数字的结果；批量结果缺失的交易单独重试一次 |
| 兜底 | 仍失败时用最近邻历史的科目，置信度 0，标 `!`。模型连续 3 次调用失败就停止调用，剩余交易全部兜底；模型名不存在则直接报错退出 |
| 标记 | 置信度 < `confidence_threshold` 输出 `!` |

## 开发

```bash
uv run pytest                                          # 单元 + 端到端测试（假模型，无需 Ollama）
BEAN_AI_OLLAMA_SMOKE=1 uv run pytest -m ollama -s      # 用假数据调用本机真实 Ollama 冒烟
```

## 暂未实现（后续迭代）

- 各银行 / PayPal 的专用 importer（需要各家导出格式的假数据样例）；
- 跨渠道去重：信用卡还款、Apple Pay、PayPal 用卡支付；
- 自动生成 `balance` 断言；
- 与账本中已有交易的重复检测。
