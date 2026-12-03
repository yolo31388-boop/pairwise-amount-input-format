# pairwise-amount-input-format

## 领域

应用开发

## 主题

金额输入格式化与光标

## 说明

光标按字符偏移还原、删除按语义单位、粘贴按宽松解析、精度按显式提示、
组合按输入法保护、提交按显示值。

`web/amountinput.py` 是一组无副作用、确定性、只用标准库的纯函数，
把金额输入框里最容易写错的六件事收敛到可以单独测试的入口：

| 缺陷 | 修复入口 | 关键机制 |
| --- | --- | --- |
| 每敲一位就重排千分位，光标跳到末尾 | `aif_caret_keep` | 按"有效字符"（数字/小数点/负号）计数还原光标，光标左、右两侧的分隔符不参与偏移；`1234` 中间的光标在变成 `1,234` 后仍停在 `1｜234` |
| 退格删逗号，实际删掉了逗号前面的数字 | `aif_delete_sep` | 千分位分隔符/空格是显示层装饰，删除时只删装饰本身，相邻数字原样保留；小数点连同小数位作为一个单位删除；返回 `display` / `display_caret` 可直接写回输入框 |
| 粘贴 `¥ 1,234.50` 解析失败，输入框变空 | `aif_paste_parse` | 去货币符号/全角/空格；`,` 与 `.` 按最右位置和小数位长度确定各自角色；支持 `1.234,50`、`(1,234.50)`、`.5`；不能解析时返回 `ok=False` 与可展示的 `error`，不静默提交空值 |
| 小数超过两位被静默截断，显示 12.34、提交 12.345 | `aif_precision_cap` / `render_amountinput` / `aif_submit_truth` | 编辑中显示多少位就保留多少位，不偷偷截断；超限时 `capped=True` 且带 `notice`，用户确认后提交值从显示文本解析，显示与提交同源 |
| 中文输入法组合中就触发格式化，拼音被打断 | `aif_compose_guard` | 组合期间返回 `True`，事件处理器跳过格式化、放行原始文本；兼容 `isComposing`、JSON 的 `"true"/"false"` 与组合串非空三种信号 |
| 界面显示与提交值不一致 | `aif_submit_truth` | 只用显示文本解析提交值，拿不到可解析文本返回 `None` 阻止提交，不再二次舍入 |

流水线入口：`load_amountinput`（默认配置/JSON 配置文件）、
`build_amountinput`（校验后的完整配置）、`render_amountinput`（显示文本）、
`validate_amountinput`（合法性 + 精度提示）、`metrics_amountinput`（输入度量）、
`audit_amountinput`（逐事件审计）、`fallback_amountinput`（非法输入安全兜底并保留
`raw`）、`determinism_amountinput`（与字典顺序无关的 SHA-256 指纹）、
`replay_amountinput`（确定性回放）。

金额内部一律用 `Decimal`，浮点入参先经过 `repr` 再解析，避免 `0.1 + 0.2`
一类误差。三个核心结果对象同时支持 `result["value"]` 与 `result.value`。

## 目录

- `web/__init__.py`
- `web/amountinput.py`：核心模块
- `tests/test_amountinput.py`：15 个参数化契约用例
- `tests/test_amountinput_behavior.py`：六项修复 + 流水线的行为回归
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。实现后：80 passed（15 契约 + 65 行为）。
