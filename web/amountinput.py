"""金额输入格式化与光标的纯函数契约。

这里的实现围绕六个容易写错的行为：

* 光标：格式化会改变字符串长度，光标按"有效字符"的偏移还原，
  而不是按格式化后的字符下标直接落回末尾；
* 删除：退格落在千分位分隔符上时，只删掉装饰性的分隔符，不误删
  分隔符前面的数字；
* 粘贴：聊天里复制来的 ``¥ 1,234.50``、全角符号、空格都要能宽松解析；
* 精度：小数位超过上限时返回显式提示，绝不静默截断；
* 组合：输入法组合期间跳过格式化，避免拼音被拆成字母；
* 提交：提交值从界面显示文本解析，显示多少就提交多少。

所有入口都是无副作用、确定性且可独立测试的纯函数，便于在输入事件、
粘贴事件和提交事件里复用。
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable, Mapping
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


DEFAULT_CONFIG = {
    "currency_symbol": "¥",
    "group_size": 3,
    "group_sep": ",",
    "decimal_sep": ".",
    "max_decimals": 2,
    "allow_negative": True,
    "fixed_decimals": None,
    "show_currency": False,
}

_CURRENCY_RE = re.compile(
    r"(?i)(rmb|cny|usd|eur|gbp|jpy)|[¥￥$€£]|元|人民币"
)
_SPACE_RE = re.compile(r"[\s  -​  　]+")
_SEPARATOR_CHARS = {",", "，", "、", "'", "_", " "}


class _Result(dict):
    """同时支持 ``result["text"]`` 与 ``result.text`` 的结果对象。

    返回字典便于直接 JSON 化、落审计日志；属性访问让调用方在输入
    事件处理器里写 ``result.value`` 更自然。``value`` 若是 Decimal，
    JSON 化前请先转成字符串，避免二进制浮点误差。
    """

    __slots__ = ()

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


class EditResult(_Result):
    """一次删除操作的结果。

    ``text`` 是删除后的原始文本，``caret`` 是删除后的光标位置，
    ``removed`` 是被删掉的字符；``decorative`` 表示这次删除命中的是
    显示层装饰（千分位分隔符/空格）而不是数值字符。``display`` 与
    ``display_caret`` 是重新格式化后的显示文本与还原后的光标位置，
    调用方可以直接写回输入框。
    """

    def __init__(self, text, caret, removed, decorative, display=None, display_caret=None):
        if display is None:
            display = text
        if display_caret is None:
            display_caret = caret
        super().__init__(
            text=text,
            caret=caret,
            removed=removed,
            decorative=bool(decorative),
            skipped=1 if decorative else 0,
            display=display,
            display_caret=display_caret,
        )


class PasteResult(_Result):
    """宽松解析粘贴内容的结果。"""

    def __init__(self, value, text, decimals, ok, capped, notice, error):
        super().__init__(
            value=value,
            text=text,
            decimals=decimals,
            ok=ok,
            capped=capped,
            notice=notice,
            error=error,
        )


class PrecisionResult(_Result):
    """精度上限处理结果。"""

    def __init__(self, value, text, decimals, capped, notice):
        super().__init__(
            value=value,
            text=text,
            decimals=decimals,
            capped=capped,
            notice=notice,
        )


def _is_significant(char: str) -> bool:
    """判断一个字符是否属于金额的语义内容。

    数字、小数点、ASCII 负号和常见的 Unicode 负号（U+2212、全角
    减号）会跟着数值一起变化；千分位分隔符、空格和货币符号只是
    显示层装饰，不应参与光标偏移计算。
    """

    return char.isdigit() or char in ".-−－"


def _caret_index(text: str, caret: int | None) -> int:
    """把外部传入的光标位置收敛到 ``0 .. len(text)`` 的闭区间。"""

    if caret is None:
        return len(text)
    try:
        position = int(caret)
    except (TypeError, ValueError):
        return len(text)
    return max(0, min(position, len(text)))


def _coerce_text(raw: object) -> str:
    """把任意输入转成用于解析的文本，浮点用 ``repr`` 避免二进制误差。"""

    if isinstance(raw, str):
        return raw
    if isinstance(raw, Decimal):
        return format(raw, "f")
    if isinstance(raw, float):
        return repr(raw)
    if isinstance(raw, Mapping):
        # 事件/状态对象里常把显示文本放在这些键上。
        for key in ("display", "text", "value", "amount", "raw", "paste"):
            if key in raw:
                return _coerce_text(raw[key])
        return ""
    if raw is None:
        return ""
    return str(raw)


def _normalise_separators(number: str) -> str:
    """把各种本地化写法收敛成 ASCII 的小数点与无分隔数字。

    同时出现 ``.`` 和 ``,`` 时，最靠右的那个视为小数点，另一个视为
    千分位分隔符；只有逗号时，按后面一组的长度判断它是小数点还是
    千分位。这样 ``1,234.50``、``1.234,50``、``1,5``、``1 234,50``
    都能解析。
    """

    if "." in number and "," in number:
        if number.rfind(".") > number.rfind(","):
            number = number.replace(",", "")
        else:
            number = number.replace(".", "").replace(",", ".")
    elif "," in number:
        parts = number.split(",")
        if len(parts) > 1 and all(len(part) == 3 for part in parts[1:]):
            number = number.replace(",", "")
        elif len(parts) == 2 and 1 <= len(parts[1]) <= 2:
            number = f"{parts[0]}.{parts[1]}"
        elif len(parts) > 2 and all(len(part) == 3 for part in parts[1:-1]):
            # 最后一段不足三位：按"最后一个逗号是小数点"处理，
            # 例如 ``1 234,50`` 去掉空格后是 ``1234,50``。
            head, tail = number.rsplit(",", 1)
            number = f"{head.replace(',', '')}.{tail}"
        else:
            # 既不是规范的三位分组，也不像两位小数的小数逗号写法，
            # 说明粘贴内容本身有问题，交给调用方按解析失败处理，
            # 而不是猜出一个数字。
            raise ValueError("千分位分组不规范")
    elif "." in number and number.count(".") > 1:
        parts = number.split(".")
        if all(len(part) == 3 for part in parts[1:]):
            number = number.replace(".", "")
        else:
            raise ValueError("千分位分组不规范")

    return number


def _parse_amount(raw: object) -> tuple[Decimal | None, int, str | None]:
    """宽松解析金额。

    返回 ``(value, decimals, error)``。解析失败时 ``value`` 为
    ``None``，并通过 ``error`` 给出人可读的原因；调用方不应把失败
    当成空值静默提交。
    """

    text = _coerce_text(raw).strip()
    if not text:
        return None, 0, "金额为空"

    normalised = unicodedata.normalize("NFKC", text)
    negative = False
    if normalised.startswith("(") and normalised.endswith(")"):
        negative = True
        normalised = normalised[1:-1]

    normalised = _CURRENCY_RE.sub("", normalised)
    normalised = _SPACE_RE.sub("", normalised)
    # 只保留数字与三种符号，字母和货币单位已经在上一步去掉。
    # 若还残留其它符号，说明文本里混了不相关的内容（如 "abc123"），
    # 这种输入不应被"捡出"一个数字，按无法解析处理更安全。
    leftover = re.sub(r"[0-9.,+\-]", "", normalised)
    if leftover:
        return None, 0, "金额格式无法解析"
    cleaned = normalised
    if not cleaned:
        return None, 0, "金额中没有可识别的数字"

    if cleaned.endswith("-") and "-" not in cleaned[:-1]:
        negative = True
        cleaned = cleaned[:-1]

    if cleaned.startswith("-"):
        negative = True
        cleaned = cleaned[1:]
    elif cleaned.startswith("+"):
        cleaned = cleaned[1:]

    # 负号/正号只允许出现在开头或结尾；中间的符号说明这是区间或
    # 拼接文本（如 ``1-2``），不能猜成一个金额。
    if any(char in "+-" for char in cleaned):
        return None, 0, "金额格式无法解析"

    cleaned = cleaned.replace("+", "").replace("-", "")
    if not any(char.isdigit() for char in cleaned):
        return None, 0, "金额中没有可识别的数字"

    # 符号只能出现在开头或结尾，中间的 `1-2` / `1,2.3,4` 是粘贴内容
    # 拼接错误，不能靠"去掉符号"猜出一个数字。
    if cleaned.count(".") > 1 and cleaned.count(",") > 1:
        return None, 0, "金额格式无法解析"

    try:
        cleaned = _normalise_separators(cleaned)
    except ValueError:
        return None, 0, "千分位分组不规范"
    if cleaned.startswith("."):
        cleaned = f"0{cleaned}"
    if cleaned.endswith("."):
        cleaned = cleaned[:-1]

    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None, 0, "金额格式无法解析"

    if not value.is_finite():
        return None, 0, "金额不是有限数"
    if negative:
        value = -value

    decimals = len(cleaned.split(".", 1)[1]) if "." in cleaned else 0
    return value, decimals, None


def _config(config: object = None) -> dict:
    """合并并校验收到的配置，非法值回退到默认值。"""

    result = dict(DEFAULT_CONFIG)
    source = config if isinstance(config, Mapping) else {}
    if source:
        result.update(source)

    try:
        result["max_decimals"] = max(0, int(result["max_decimals"]))
    except (TypeError, ValueError):
        result["max_decimals"] = DEFAULT_CONFIG["max_decimals"]

    try:
        result["group_size"] = max(0, int(result["group_size"]))
    except (TypeError, ValueError):
        result["group_size"] = DEFAULT_CONFIG["group_size"]

    fixed = result.get("fixed_decimals")
    if fixed is not None:
        try:
            result["fixed_decimals"] = max(0, min(int(fixed), result["max_decimals"]))
        except (TypeError, ValueError):
            result["fixed_decimals"] = None

    result["allow_negative"] = bool(result.get("allow_negative", True))
    result["show_currency"] = bool(result.get("show_currency", False))
    return result


def _group_digits(integer: str, separator: str, size: int) -> str:
    """从右往左给整数部分补千分位，不改变原有前导零。"""

    if size <= 0 or len(integer) <= size:
        return integer
    chunks = []
    while integer:
        chunks.append(integer[-size:])
        integer = integer[:-size]
    return separator.join(reversed(chunks))


def _format_decimal(
    value: Decimal,
    config: dict,
    decimals: int | None = None,
    cap: bool = True,
) -> tuple[str, bool]:
    """按配置格式化金额，返回 ``(text, was_capped)``。

    ``cap`` 为 ``True`` 时才把超限的小数位四舍五入到上限；编辑中的
    显示走 ``cap=False``，用户输入多少位就显示多少位，避免界面在
    用户打字时把第三位小数静默吞掉。需要截断时由
    ``aif_precision_cap`` / ``aif_paste_parse`` 显式给出提示。
    """

    max_decimals = int(config["max_decimals"])
    if decimals is None:
        exponent = value.as_tuple().exponent
        decimals = max(0, -exponent) if exponent < 0 else 0

    capped = cap and decimals > max_decimals
    if capped:
        quantum = Decimal(1).scaleb(-max_decimals)
        value = value.quantize(quantum, rounding=ROUND_HALF_UP)
        decimals = max_decimals

    fixed = config.get("fixed_decimals")
    if (
        fixed is not None
        and fixed <= max_decimals
        and (cap or decimals <= fixed)
    ):
        quantum = Decimal(1).scaleb(-fixed) if fixed else Decimal(1)
        value = value.quantize(quantum, rounding=ROUND_HALF_UP)
        decimals = fixed

    body = format(abs(value), "f")
    if "." in body:
        integer, fraction = body.split(".", 1)
    else:
        integer, fraction = body, ""
    if decimals:
        fraction = fraction.ljust(decimals, "0")[:decimals]

    grouped = _group_digits(integer, config["group_sep"], int(config["group_size"]))
    text = f"{grouped}.{fraction}" if fraction else grouped
    if value < 0:
        text = f"-{text}"
    if config["show_currency"]:
        text = f"{config['currency_symbol']} {text}"
    return text, capped


def aif_caret_keep(
    text: str,
    caret: int | str | None = None,
    formatted: str | int | None = None,
    after: str | None = None,
) -> int:
    """格式化后还原光标位置。

    ``text`` 是格式化前的文本，``caret`` 是格式化前的光标，``formatted``
    是格式化后的文本。函数先数出光标左边有多少个有效字符（数字、
    小数点和负号），再在新文本中找到同样数量的有效字符之后的位置。
    这样 ``1234`` 中间的光标在变成 ``1,234`` 后仍停在 ``1|234``，
    不会跳到末尾；而分隔符不会干扰计数。光标在所有有效字符之前时
    停在第一个有效字符前（货币前缀之后）。

    也兼容 ``aif_caret_keep(before, after)`` 的调用顺序：第二个参数
    是字符串时会按"格式化前 / 格式化后"理解，光标默认取原文本末尾。
    """

    if isinstance(text, Mapping):
        state = text
        for key in ("caret", "cursor", "caret_index", "offset"):
            if key in state:
                caret = state[key]
                break
        for key in ("formatted", "after", "display"):
            if key in state:
                formatted = state[key]
                break
        text = _coerce_text(state)

    # (before, after) 形式：第二个位置参数实际上是格式化后的文本。
    if isinstance(caret, str):
        if formatted is None:
            formatted, caret = caret, None
        elif isinstance(formatted, int):
            # (before, after, caret) 形式。
            caret, formatted = formatted, caret
        elif isinstance(formatted, str) and formatted.isdigit():
            # (before, after, caret) 且光标以字符串传入。
            caret, formatted = int(formatted), caret

    if not isinstance(text, str):
        text = _coerce_text(text)
    if after is not None:
        formatted = after

    position = _caret_index(text, caret)
    if formatted is None:
        return position
    if not isinstance(formatted, str):
        formatted = _coerce_text(formatted)

    significant = sum(1 for char in text[:position] if _is_significant(char))
    if significant == 0:
        for index, char in enumerate(formatted):
            if _is_significant(char):
                return index
        return len(formatted)

    seen = 0
    for index, char in enumerate(formatted):
        if _is_significant(char):
            seen += 1
            if seen == significant:
                return index + 1
    return len(formatted)


def _redisplay(text: str, caret: int, config: object = None) -> tuple[str, int]:
    """把删除后的原始文本重新格式化，并还原光标。

    删除操作返回的是未格式化的原始文本；上层要写回输入框时还需要
    重新分组千分位，并按有效字符偏移把光标放回原来的位置。文本在
    删除后暂时无法解析（例如只剩一个负号）时原样保留，避免界面闪空。
    """

    cfg = _config(config)
    # 这里的 ``text`` 是界面上带千分位的显示文本，分隔符确定是分组符，
    # 不能交给宽松解析器按"小数逗号"去猜（``1,34`` 会被误读成 1.34）。
    # 先把分组符摘掉再解析，小数点的含义才不会被改写。
    plain = text
    group_sep = cfg.get("group_sep")
    if group_sep:
        plain = plain.replace(group_sep, "")
    plain = _SPACE_RE.sub("", plain)
    parsed, decimals, _error = _parse_amount(plain)
    if parsed is None:
        return text, max(0, min(caret, len(text)))
    # 小数位保持删除后的原始文本，避免重新格式化把小数的末尾零吃掉，
    # 导致光标跳位（``12.30`` 删一位后不应显示成 ``12.3``）。
    if "." in plain:
        decimals = len(plain.split(".", 1)[1])
    display, _capped = _format_decimal(parsed, cfg, decimals=decimals, cap=False)
    return display, aif_caret_keep(text, caret, display)


def aif_delete_sep(
    text: str,
    caret: int | None = None,
    key: str | int = "backspace",
    separator: str = ",",
    config: object = None,
) -> EditResult:
    """按语义单位删除，而不是按原始字符删除。

    千分位逗号、空格和货币符号只是显示层装饰，不属于数值本身。
    退格/前向删除落在逗号上时只删掉这个逗号，后面的数字原样保留，
    重新格式化会自动补回正确的分组，因此不会出现"删掉逗号却少了
    一位数字"的情况。小数点连同它后面的小数位作为一个单位删除，
    避免把 ``12.34`` 变成没有意义的 ``1234``。

    ``key`` 支持 ``"backspace"`` / ``"delete"`` 等字符串，也支持
    负数为退格、正数为前向删除的整数。
    """

    if isinstance(text, Mapping):
        state = text
        for key in ("caret", "cursor", "caret_index", "offset"):
            if key in state and caret is None:
                caret = state[key]
                break
        if "key" in state:
            key = state["key"]
        text = _coerce_text(state)
    elif not isinstance(text, str):
        text = _coerce_text(text)
    if caret is None:
        caret = len(text)
    else:
        caret = max(0, min(int(caret), len(text)))

    if isinstance(key, int):
        step = -1 if key < 0 else 1
    else:
        step = 1 if str(key).lower() in {"delete", "del", "forward", "+1", "1"} else -1

    separators = {separator, ",", "，"} if separator else {",", "，"}
    # 退格看光标左边的字符；前向删除看光标所在（即光标右边）的字符。
    position = caret - 1 if step < 0 else caret

    if not 0 <= position < len(text):
        return EditResult(text, caret, "", False)

    char = text[position]

    if char == ".":
        # 小数点连同它后面的小数位作为一个语义单位删除：退格删掉小数点
        # 不应把 ``12.34`` 变成没有意义的 ``1234``。
        end = position
        while end + 1 < len(text) and text[end + 1].isdigit():
            end += 1
        removed = text[position : end + 1]
        new_text = text[:position] + text[end + 1 :]
        display, display_caret = _redisplay(new_text, position, config)
        return EditResult(new_text, position, removed, False, display, display_caret)

    if char in separators or char in "  ":
        # 千分位分隔符、空格、货币符号只是显示层装饰，不属于数值本身。
        # 删除装饰时只删它自己，后面的数字原样保留；下一次格式化会按
        # 正确的分组把分隔符补回去，因此不会出现"删逗号却少了一位数字"。
        new_text = text[:position] + text[position + 1 :]
        display, display_caret = _redisplay(new_text, position, config)
        return EditResult(new_text, position, char, True, display, display_caret)

    removed = char
    new_text = text[:position] + text[position + 1 :]
    display, display_caret = _redisplay(new_text, position, config)
    return EditResult(new_text, position, removed, False, display, display_caret)


def aif_paste_parse(raw: object, max_decimals: int | None = None) -> PasteResult:
    """宽松解析从外部粘贴进来的金额。

    支持货币符号、全角字符、任意空格、千分位逗号、负数括号与
    本地化小数逗号。超过精度上限时不会静默截断，而是按显式提示
    的语义返回 ``capped=True`` 与 ``notice``；调用方应把这段提示
    展示给用户，再决定是否采用四舍五入后的值。
    """

    value, decimals, error = _parse_amount(raw)
    cfg = _config({"max_decimals": max_decimals} if max_decimals is not None else None)
    if value is None:
        return PasteResult(None, "", 0, False, False, None, error)

    text, capped = _format_decimal(value, cfg, decimals=decimals)
    notice = None
    if capped:
        notice = (
            f"小数位超过 {cfg['max_decimals']} 位，显示值已按四舍五入保留 "
            f"{cfg['max_decimals']} 位，提交将使用显示值。"
        )
        parsed, parsed_decimals, _ = _parse_amount(text)
        if parsed is not None:
            value, decimals = parsed, parsed_decimals

    return PasteResult(value, text, decimals, True, capped, notice, None)


def aif_precision_cap(
    value: object,
    max_decimals: int = 2,
    rounding: str = ROUND_HALF_UP,
) -> PrecisionResult:
    """按显式提示处理小数位上限。

    小数位未超限时原样返回；超限时按 ``rounding`` 四舍五入到
    ``max_decimals`` 位，并在 ``notice`` 中说明发生了舍入。调用方
    必须把 ``notice`` 展示出来，不能只改值不说，否则用户会看到
    12.34 却不知道数据库里原本要存的是 12.345。
    """

    parsed_value, decimals, error = _parse_amount(value)
    cfg = _config({"max_decimals": max_decimals})
    if parsed_value is None:
        return PrecisionResult(None, "", 0, False, None)

    if rounding not in {
        ROUND_HALF_UP,
        "ROUND_HALF_UP",
        "ROUND_HALF_EVEN",
        "ROUND_DOWN",
        "ROUND_UP",
        "ROUND_FLOOR",
        "ROUND_CEILING",
    }:
        rounding = ROUND_HALF_UP

    max_decimals = cfg["max_decimals"]
    if decimals <= max_decimals:
        text, _ = _format_decimal(parsed_value, cfg, decimals=decimals)
        return PrecisionResult(parsed_value, text, decimals, False, None)

    quantum = Decimal(1).scaleb(-max_decimals)
    capped_value = parsed_value.quantize(quantum, rounding=rounding)
    text, _ = _format_decimal(capped_value, cfg, decimals=max_decimals)
    notice = (
        f"小数位超过 {max_decimals} 位，已按四舍五入保留 {max_decimals} 位；"
        f"界面显示与提交值均为 {text}。"
    )
    return PrecisionResult(capped_value, text, max_decimals, True, notice)


def _truthy(value: object) -> bool:
    """把 DOM 风格的布尔字段收敛成 Python 布尔值。

    ``event.isComposing`` 可能是 ``True/False``，也可能来自 JSON 的
    ``"true"/"false"``；字符串 ``"false"`` 在 Python 里是真值，必须
    单独识别，否则组合状态会被误判。
    """

    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on", "y", "t"}
    if isinstance(value, Mapping):
        return any(_truthy(value.get(key)) for key in ("isComposing", "composing"))
    return bool(value)


def _is_composing(composing: object) -> bool:
    """判定组合状态，兼容 ``isComposing`` 布尔字段与组合串字段。

    ``composing=True`` / ``{"isComposing": True}`` 表示组合中；
    ``{"composition": "nihao"}`` 这类带组合串的状态同样表示组合中，
    因此 ``composition`` 字段只要非空即视为组合中，空串表示已结束。
    """

    if isinstance(composing, Mapping):
        for key in ("isComposing", "is_composing", "composing"):
            if key in composing:
                return _truthy(composing[key])
        if "composition" in composing:
            return bool(composing["composition"])
        return False
    return _truthy(composing)


def aif_compose_guard(composing: object = False) -> bool:
    """输入法组合期间保护。

    返回 ``True`` 表示当前处于 IME 组合状态，输入事件处理器应当
    直接放行原始文本、跳过格式化。等 ``compositionend`` 之后再做
    一次整体格式化，拼音就不会在组合中途被拆成字母。
    """

    return _is_composing(composing)


def aif_submit_truth(displayed: object, max_decimals: int | None = None) -> Decimal | None:
    """提交时按显示值解析。

    提交值只从界面显示文本解析，忽略底层未格式化的原始输入。这样
    显示 ``12.34`` 时提交的就是 12.34，不会把隐藏的 12.345 提上去；
    显示文本带货币符号或千分位也能正确解析。无法解析时返回
    ``None``，调用方应当阻止提交而不是提交空值。

    ``max_decimals`` 只用于说明当前配置；本函数不会二次舍入显示值，
    否则又会造成"显示一个值、提交另一个值"。精度超限应当在输入或
    粘贴时由 ``aif_precision_cap`` / ``aif_paste_parse`` 显式提示，
    并让用户确认舍入后的显示值。
    """

    value, _decimals, _error = _parse_amount(displayed)
    return value


def load_amountinput(source: object = None) -> dict:
    """加载金额输入配置。

    ``source`` 可以是配置映射，也可以是 JSON 配置文本/JSON 文件路径；
    缺失或无法读取时返回默认配置，保证输入框总能以安全值启动。
    """

    cfg = dict(DEFAULT_CONFIG)
    if isinstance(source, Mapping):
        cfg.update(source)
    elif isinstance(source, (str, bytes)):
        text = source.decode() if isinstance(source, bytes) else source
        stripped = text.strip()
        if stripped.startswith("{"):
            try:
                loaded = json.loads(stripped)
                if isinstance(loaded, Mapping):
                    cfg.update(loaded)
            except ValueError:
                pass
        elif text and ("/" in text or text.endswith(".json")):
            try:
                with open(text, "r", encoding="utf-8") as handle:
                    loaded = json.load(handle)
                if isinstance(loaded, Mapping):
                    cfg.update(loaded)
            except (OSError, ValueError, TypeError):
                pass
    return _config(cfg)


def build_amountinput(config: object = None) -> dict:
    """构建一份完整的、已校验的输入配置。

    返回的字典包含格式化的所有必要字段，调用方可以把它传给
    ``render_amountinput`` / ``validate_amountinput``，避免各处
    各算一套分隔符与精度。
    """

    cfg = _config(config)
    cfg["valid"] = True
    return cfg


def render_amountinput(value: object, config: object = None) -> str:
    """把金额渲染成界面显示文本。

    解析失败时返回空字符串（界面显示为空，而不是旧值）。输入中
    有多少位小数就显示多少位，不会在用户打字时静默截到上限；需要
    按上限舍入时由 ``aif_precision_cap`` / ``aif_paste_parse`` 显式
    给出提示，再由 ``aif_submit_truth`` 按显示值提交。
    """

    if isinstance(value, Mapping):
        for key in ("text", "display", "value", "amount", "raw"):
            if key in value:
                value = value[key]
                break
        else:
            value = ""

    cfg = _config(config)
    parsed, decimals, _error = _parse_amount(value)
    if parsed is None:
        return ""
    text, _capped = _format_decimal(parsed, cfg, decimals=decimals, cap=False)
    return text


def validate_amountinput(value: object, config: object = None) -> dict:
    """校验金额并给出可展示的结果。

    返回 ``ok``、规范文本、解析出的数值以及错误列表。精度超限不算
    格式错误，但会设置 ``precision_exceeded`` 与 ``notice``，提醒
    调用方在提交前显式确认四舍五入后的显示值。
    """

    cfg = _config(config)
    parsed, decimals, error = _parse_amount(value)
    errors = []
    notice = None
    precision_exceeded = False

    if parsed is None:
        errors.append(error or "金额格式无法解析")
        ok = False
        text = ""
    else:
        ok = True
        if parsed < 0 and not cfg["allow_negative"]:
            errors.append("不允许输入负数")
            ok = False
        if decimals > cfg["max_decimals"]:
            precision_exceeded = True
            notice = (
                f"小数位超过 {cfg['max_decimals']} 位；界面仍原样显示用户输入，"
                "提交前请先确认四舍五入到上限后的值。"
            )
        text, _capped = _format_decimal(parsed, cfg, decimals=decimals, cap=False)

    return {
        "ok": ok,
        "value": parsed,
        "text": text,
        "decimals": decimals,
        "max_decimals": cfg["max_decimals"],
        "precision_exceeded": precision_exceeded,
        "notice": notice,
        "errors": errors,
    }


def metrics_amountinput(value: object = None, config: object = None) -> dict:
    """计算与一次输入相关的基础度量。

    这些数字用于埋点和调试：原始长度、有效字符数、分隔符数量、
    小数位以及解析是否成功。它们只依赖输入本身，不依赖 DOM。
    """

    text = _coerce_text(value)
    parsed, decimals, error = _parse_amount(text)
    separator_count = sum(1 for char in text if char in _SEPARATOR_CHARS)
    return {
        "length": len(text),
        "significant": sum(1 for char in text if _is_significant(char)),
        "separators": separator_count,
        "decimals": decimals,
        "valid": parsed is not None,
        "value": parsed,
        "error": error,
    }


def _event_value(event: object) -> object:
    """从事件对象里取出要解析的金额。"""

    if isinstance(event, Mapping):
        for key in ("display", "text", "value", "amount"):
            if key in event:
                return event[key]
        return ""
    return event


def audit_amountinput(events: object = None, config: object = None) -> list:
    """审计一组输入事件，返回逐条记录。

    每条记录都包含原始输入、是否合法、显示值和解析值。传入单个
    值时会当作只包含一个事件的批次；传入空值则返回空列表。审计
    结果不依赖当前界面状态，适合在提交前后落日志。
    """

    if events is None:
        return []
    if isinstance(events, Mapping) or not isinstance(events, Iterable) or isinstance(events, (str, bytes)):
        batch = [events]
    else:
        batch = list(events)

    records = []
    for index, event in enumerate(batch):
        raw = _event_value(event)
        validation = validate_amountinput(raw, config)
        records.append(
            {
                "index": index,
                "input": _coerce_text(raw),
                "ok": validation["ok"],
                "display": validation["text"],
                "value": validation["value"],
                "precision_exceeded": validation["precision_exceeded"],
                "errors": validation["errors"],
            }
        )
    return records


def fallback_amountinput(value: object = None, config: object = None) -> dict:
    """无法解析时返回安全兜底状态。

    空值或非法输入统一回落到数值 0 / 空显示，并带上 ``reason``；
    合法输入直接返回规范化后的显示与数值。兜底值不会沿用上一次
    的旧状态，避免用户看到旧金额却提交了空值。

    兜底时原始文本原样保留在 ``raw`` 里，方便上层恢复用户刚粘贴的
    内容，而不是让输入框看起来"变空又说不清为什么"。
    """

    cfg = _config(config)
    raw_text = _coerce_text(value)
    parsed, decimals, error = _parse_amount(value)
    if parsed is None:
        return {
            "value": Decimal(0),
            "text": "",
            "raw": raw_text,
            "ok": False,
            "reason": error or "金额为空",
            "max_decimals": cfg["max_decimals"],
        }

    text, _capped = _format_decimal(parsed, cfg, decimals=decimals, cap=False)
    return {
        "value": parsed,
        "text": text,
        "raw": raw_text,
        "ok": True,
        "reason": None,
        "max_decimals": cfg["max_decimals"],
    }


def _canonical(value: object) -> str:
    """生成与字典顺序无关的稳定字符串，供确定性哈希使用。"""

    if isinstance(value, Decimal):
        return f"dec:{format(value, 'f')}"
    if isinstance(value, Mapping):
        items = sorted((str(key), _canonical(item)) for key, item in value.items())
        return "{" + ",".join(f"{key}:{item}" for key, item in items) + "}"
    if isinstance(value, (list, tuple, set, frozenset)):
        return "[" + ",".join(_canonical(item) for item in value) + "]"
    if isinstance(value, str):
        return f"str:{value}"
    if isinstance(value, bool):
        return f"bool:{value}"
    return f"{type(value).__name__}:{value!r}"


def determinism_amountinput(*values: object) -> str:
    """为同一组输入生成稳定指纹。

    使用 SHA-256 而不是内置 ``hash``，保证跨进程、跨机器重放时
    结果一致；字典按 key 排序，列表保留顺序。
    """

    payload = "|".join(_canonical(value) for value in values)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def replay_amountinput(events: object = None, config: object = None) -> dict:
    """确定性地回放一组输入事件。

    ``events`` 可以是单个值、值列表或带 ``text`` / ``value`` 的事件
    对象。每个事件都重新走一遍解析、格式化与校验，返回逐帧状态
    及最终显示值；不做任何随机或时间相关操作，因此相同事件序列
    总会得到相同结果。
    """

    if events is None:
        batch = []
    elif isinstance(events, Mapping) or isinstance(events, (str, bytes)) or not isinstance(events, Iterable):
        batch = [events]
    else:
        batch = list(events)

    states = []
    for index, event in enumerate(batch):
        raw = _event_value(event)
        validation = validate_amountinput(raw, config)
        states.append(
            {
                "index": index,
                "input": _coerce_text(raw),
                "display": validation["text"],
                "value": validation["value"],
                "ok": validation["ok"],
                "precision_exceeded": validation["precision_exceeded"],
            }
        )

    final = states[-1] if states else {"display": "", "value": None, "ok": False}
    return {
        "states": states,
        "final_display": final["display"],
        "final_value": final["value"],
        "deterministic": determinism_amountinput(states),
    }
