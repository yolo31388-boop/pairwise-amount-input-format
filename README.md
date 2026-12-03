# pairwise-amount-input-format

## 领域

应用开发

## 主题

金额输入格式化与光标

## 说明

光标按字符偏移还原、粘贴按宽松解析、提交按显示值。

## 目录

- `web/__init__.py`
- `web/amountinput.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_amountinput.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
