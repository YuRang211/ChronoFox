"""앱 전체 모서리 모양(둥글게/각지게) 설정.

QSS와 QPainter 반경을 쓰는 곳은 모두 ``corner(px)``를 거친다. 모양은 프로세스 전역
하나이므로 모듈 상태로 두고, ``FoxCalendarApp``이 시작과 설정 변경 때 ``sync_corner_style``로
store 값을 반영한 뒤 스타일을 다시 적용한다. 점·색 견본·슬라이더 손잡이·원형 버튼처럼
모양 자체가 원인 요소는 모서리가 아니므로 이 함수를 거치지 않는다.
"""

from __future__ import annotations

CORNER_STYLE_DEFAULT = "rounded"
CORNER_STYLES = ("rounded", "square")

_square = False


def normalized_corner_style(config) -> str:
    """``config.get``만 있으면 되는 duck-typed 설정에서 유효한 모서리 모양을 고른다."""
    style = str(config.get("corner_style", CORNER_STYLE_DEFAULT))
    return style if style in CORNER_STYLES else CORNER_STYLE_DEFAULT


def sync_corner_style(config) -> None:
    """설정값을 전역 모서리 모양에 반영한다. 이미 그린 위젯은 호출자가 다시 스타일링한다."""
    global _square
    _square = normalized_corner_style(config) == "square"


def is_square() -> bool:
    return _square


def corner(px: float) -> float:
    """현재 모양에 맞는 모서리 반경. 각지게 모드에서는 0이다."""
    return 0 if _square else px
