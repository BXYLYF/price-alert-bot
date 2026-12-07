"""
提醒的存储 —— 把所有价格提醒保存在一个 JSON 文件里，机器人重启后不会丢。

文件默认在 data/alerts.json，可以直接用记事本打开看，长这样：
{
  "next_id": 2,
  "alerts": [
    {"id": 1, "chat_id": 123456, "symbol": "BTCUSDT", "market": "crypto",
     "target": 100000.0, "direction": "above", "note": "突破前高",
     "created_at": "2026-12-07T15:00:00+00:00"}
  ]
}
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path


@dataclass
class Alert:
    id: int
    chat_id: int      # 提醒发给哪个 Telegram 聊天
    symbol: str       # 统一格式的代码，如 BTCUSDT、AAPL
    market: str       # "crypto" 或 "stock"
    target: float     # 目标价
    direction: str    # "above" = 涨到目标价时提醒；"below" = 跌到目标价时提醒
    note: str = ""
    created_at: str = ""

    def is_hit(self, price: float) -> bool:
        """当前价格是否已经到达目标价。"""
        if self.direction == "above":
            return price >= self.target
        return price <= self.target


class AlertStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.next_id = 1
        self.alerts: list[Alert] = []
        self._load()

    # ---- 读写文件 ----

    def _load(self) -> None:
        if not self.path.exists():
            return
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.next_id = data.get("next_id", 1)
        self.alerts = [Alert(**a) for a in data.get("alerts", [])]

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {"next_id": self.next_id, "alerts": [asdict(a) for a in self.alerts]}
        # 先写到临时文件，再一步替换掉原文件：就算写到一半程序被杀，原文件也不会损坏
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    # ---- 增删查 ----

    def add(self, chat_id: int, symbol: str, market: str, target: float,
            direction: str, note: str = "") -> Alert:
        alert = Alert(
            id=self.next_id, chat_id=chat_id, symbol=symbol, market=market,
            target=target, direction=direction, note=note,
            created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        self.next_id += 1
        self.alerts.append(alert)
        self._save()
        return alert

    def remove(self, chat_id: int, alert_id: int) -> bool:
        """删除一条提醒（只能删自己聊天里的）。删到了返回 True。"""
        before = len(self.alerts)
        self.alerts = [a for a in self.alerts if not (a.id == alert_id and a.chat_id == chat_id)]
        if len(self.alerts) != before:
            self._save()
            return True
        return False

    def clear(self, chat_id: int) -> int:
        """删除某个聊天的全部提醒，返回删除的数量。"""
        before = len(self.alerts)
        self.alerts = [a for a in self.alerts if a.chat_id != chat_id]
        removed = before - len(self.alerts)
        if removed:
            self._save()
        return removed

    def exists(self, alert_id: int) -> bool:
        return any(a.id == alert_id for a in self.alerts)

    def for_chat(self, chat_id: int) -> list[Alert]:
        return [a for a in self.alerts if a.chat_id == chat_id]

    def for_market(self, market: str) -> list[Alert]:
        return [a for a in self.alerts if a.market == market]
