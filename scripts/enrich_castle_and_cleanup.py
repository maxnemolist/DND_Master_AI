"""Enrich «Старый замок»/«Корабль» and clean up 2026-12-08 playtest debris.

Castles ships locations in data/realmai.db gain full descriptions,
item descriptions, doors/traps/secrets in state_flags and combat
zones so LOOK/SEARCH/INTERACT have canon content instead of a stub.
campaign.db cleanup removes duplicate herb-greeting quests and
paraphrased castle quests/facts from that session, supersedes
duplicate pending trade offers, reprices Edda's herb offers to the
quoted 3 медяка and refunds the 1-золотой overcharge.

Run while the bot is stopped (a running process overwrites locations
from its in-memory session cache on the next checkpoint):

    python scripts/enrich_castle_and_cleanup.py [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CAMPAIGN_ID = "55405c6d-1a36-45ba-8d98-b3c24516d8e2"

CASTLE_DESCRIPTION = (
    "Старый замок Воронца стоит на голом холме за городскими стенами и "
    "девятнадцать лет пустеет после пожара: замковая стража сгорела почти "
    "целиком, а уцелевшего привратника Лудвига удар сорвавшегося колокола "
    "огоревшей надвратной башни контузил — с тех пор он глух. Дорога от "
    "Воронца подходит к обгоревшим воротам: створки почернели и "
    "перекосило, но тяжёлый засов и ключ привратника до сих пор работают. "
    "За воротами — заросший сорняками двор: колодец с воротом и цепью, к "
    "северу развалины главного зала (каменный остов, печная труба и "
    "обгоревшие балки), к западу — столбы и груда золы на месте конюшни. "
    "У ворот в пристройке с уцелевшей крышей живёт Лудвиг: там пахнет "
    "дымом, сухарями и воском, а ладонь он прикладывает к камню башни "
    "ночами и по вибрации «слышит» пение наверху. Главная башня в глубине "
    "двора — единственная часть замка, почти не тронутая огнём: дубовая "
    "дверь, внутри тёмный нижний зал и винтовая каменная лестница наверх. "
    "Наверху единственное окно, в котором по ночам горит свет и видны "
    "певцы, открывающие рты на коронационных гимнах; днём наверху пусто, "
    "только пыль, зола и следы многих ног в пепле."
)
CASTLE_ARRIVAL_HOOK = (
    "Дорога от Воронца выводит на голый холм к обгоревшим воротам "
    "старого замка; за ними — пустой двор, глухой привратник Лудвиг у "
    "сторожевой будки и тёмная башня с окном, в котором по ночам горит свет."
)
CASTLE_ITEMS = [
    "обгоревшие ворота замка",
    "сторожевая будка Лудвига у ворот",
    "сторожевой колокол у ворот",
    "колодец во дворе",
    "развалины главного зала",
    "дверь башни",
    "винтовая лестница башни",
    "окно башни, в котором горит свет",
    "круг певчих мест у окна",
    "лестница к окну башни",
]
CASTLE_ITEM_DESCRIPTIONS = {
    "обгоревшие ворота замка": "Почерневшие створки с тяжёлым засовом; запираются на ключ привратника, Лудвиг открывает ворота только своим и тем, кто пришёл по делу Эдды.",
    "сторожевая будка Лудвига у ворот": "Низкая пристройка с уцелевшей крышей: лежанка, сухари, воск и ночной журнал на стене; Лудвиг глух и общается жестами и записками.",
    "сторожевой колокол у ворот": "Небольшой колокол на столбе у будки: звон созывает Лудвига к воротам или предупреждает двор об опасности.",
    "колодец во дворе": "Каменный сруб с воротом, цепью и ведром; вода тёмная, пахнет тиной, на дне что-то блестит в солнечный день.",
    "развалины главного зала": "Каменный остов и печная труба к северу от двора; обугленные балки лежат крест-накрест, под ними — зола, битая посуда и кости прежних пиров.",
    "дверь башни": "Тяжёлая дубовая дверь с кованой оковкой; Лудвиг отпирал её для героев и оставил незапертой, пока они внутри.",
    "винтовая лестница башни": "Каменные ступени по кругу вокруг столба; наверху ступени прогнили и крошатся под ногой — подниматься нужно глядя под ноги.",
    "окно башни, в котором горит свет": "Единственное окно верхней площадки; ночью за стеклом движутся певцы и открывают рты, днём оно тёмное и закопчённое изнутри.",
    "круг певчих мест у окна": "Двенадцать низких певческих мест полукругом к окну; на камне — круги воска от свечей и царапины от подставок для гимнов.",
    "лестница к окну башни": "Свежесобранная героями лестница у северной стены башни; скрипит и шатается под весом человека.",
}
CASTLE_STATE_FLAGS = {
    "door:Ворота замка:open": False,
    "door:Ворота замка:locked": True,
    "door:Ворота замка:unlocks:Воронец": True,
    "door:Ворота замка:key:ключ привратника от ворот": True,
    "door:Дверь башни:open": False,
    "door:Дверь башни:locked": False,
    "trap:прогнившая ступень винтовой лестницы:armed": True,
    "trap:прогнившая ступень винтовой лестницы:discovered": False,
    "secret:следы ног в золе у окна:found": False,
    "secret:ночной журнал Лудвига:found": False,
    "secret:обгоревшая партитура коронационных гимнов:found": False,
    "mechanism:сторожевой колокол у ворот:activated": False,
    "exit:Воронец:unlocked": True,
    "arrival_hook_shown": True,
}
CASTLE_ZONES = [
    {"name": "Двор у ворот", "description": "Пустой двор между воротами и башней; сорняки, зола, колодец.", "adjacent_zone_names": ["Развалины главного зала", "Нижний зал башни"], "tags": []},
    {"name": "Развалины главного зала", "description": "Остов зала с балками; укрытия за печной трубой, земля под ногами зыбкая.", "adjacent_zone_names": ["Двор у ворот"], "tags": ["cover", "difficult_terrain"]},
    {"name": "Нижний зал башни", "description": "Тёмный круглый зал у подножия лестницы; свет только из двери.", "adjacent_zone_names": ["Двор у ворот", "Винтовая лестница"], "tags": ["obscured"]},
    {"name": "Винтовая лестница", "description": "Каменная спираль вверх; узко, ступени прогнили наверху.", "adjacent_zone_names": ["Нижний зал башни", "Площадка у горящего окна"], "tags": ["difficult_terrain"]},
    {"name": "Площадка у горящего окна", "description": "Верхняя площадка у единственного окна; круг певчих мест, возвышение над двором.", "adjacent_zone_names": ["Винтовая лестница"], "tags": ["elevated"]},
]

SHIP_DESCRIPTION = (
    "Палуба корабля капитана Рагнара Вейла у причала Воронца: высокая "
    "мачта с канатами и снастями, дверь каюты в корме, груз под брезентом "
    "— бочки с солью, тюки шерсти и несколько ящиков с коронной печатью. "
    "У борта боцман Хаген и матрос Сив коротают время за починкой сети и "
    "сортировкой снастей; скрипят доски, пахнет смолой, солью и пеплом. "
    "Капитан в это время на пристани: на корабль он пускает только своих "
    "матросов и тех, кого попросил присмотреть за грузом."
)
SHIP_ITEMS = ["канат на мачте", "дверь каюты", "груз под брезентом", "снасти у борта"]
SHIP_ITEM_DESCRIPTIONS = {
    "канат на мачте": "Толстый такелажный канат от мачты к бушприту; новый, смолёный, режется ножом быстро, но матросы этого не одобрят.",
    "дверь каюты": "Дверь капитанской каюты в корме, заперта на ключ капитана; за дверью видны только край стола и свеча в фонаре.",
    "груз под брезентом": "Бочки с солью, тюки шерсти и ящики с коронной печатью; под брезентом на палубе, опечатаны и пересчитаны по накладной капитана.",
    "снасти у борта": "Сеть, крюки, блоки и запасные снасти у борта; боцман Хаген чинит сеть и следит, чтобы лишние руки ничего не трогали.",
}
SHIP_STATE_FLAGS = {
    "door:дверь каюты:open": False,
    "door:дверь каюты:locked": True,
    "door:дверь каюты:key:ключ капитана от каюты": True,
    "secret:опечатанный тюк под брезентом:found": False,
    "arrival_hook_shown": True,
}
SHIP_ARRIVAL_HOOK = (
    "С пристани по сходням — на палубу корабля капитана Рагнара Вейла: "
    "мачта, скрипучие доски и груз под брезентом под ветром с фьордов."
)

LUDWIG_KNOWLEDGE_ADD = [
    "В ночном журнале у сторожевой будки Лудвиг помечает дни, когда башня «пела»: вибрация гимнов идёт от верхней площадки башни, а не от города.",
    "Лестница на башню внутри опасна: верхние ступени прогнили и могут обвалиться под весом человека, если идти не глядя.",
]
EDDA_PERSONALITY_OLD = "на любой неудобный вопрос неизменно отвечает похвалой какой-нибудь городской мелочи — свежей побелке стен, запаху смолы с пристани или новому мосту через реку"
EDDA_PERSONALITY_NEW = "вопрос, грозящий выдать её тайну, один раз за разговор пытается отвести похвалой городской мелочи (свежая побелка стен, запах смолы у пристани, новый мост через реку), но прямые вопросы о городе и людях чаще всего встречает честно и подробно"


def _upsert_location(db, name, values):
    cols = [row[1] for row in db.execute("PRAGMA table_info(locations)").fetchall()]
    existing = db.execute(
        "SELECT id FROM locations WHERE campaign_id=? AND name=?", (CAMPAIGN_ID, name),
    ).fetchone()
    payload = {k: v for k, v in values.items() if k in cols}
    if existing is None:
        payload.setdefault("name", name)
        payload.setdefault("campaign_id", CAMPAIGN_ID)
        payload.setdefault("generated", 1)
        names = ", ".join(payload)
        marks = ", ".join("?" for _ in payload)
        db.execute(f"INSERT INTO locations ({names}) VALUES ({marks})", list(payload.values()))
        return f"inserted location {name}"
    assignments = ", ".join(f"{k}=?" for k in payload)
    db.execute(
        f"UPDATE locations SET {assignments} WHERE campaign_id=? AND name=?",
        [*payload.values(), CAMPAIGN_ID, name],
    )
    return f"enriched location {name}"


def enrich_realmai(db: sqlite3.Connection) -> list[str]:
    lines = []
    lines.append(_upsert_location(db, "Старый замок", {
        "description": CASTLE_DESCRIPTION,
        "arrival_hook": CASTLE_ARRIVAL_HOOK,
        "connections": json.dumps(["Воронец"], ensure_ascii=False),
        "exit_aliases": json.dumps({"Воронец": ["город", "назад в город", "ворота", "воронец"]}, ensure_ascii=False),
        "npcs_present": json.dumps(["Лудвиг"], ensure_ascii=False),
        "items_available": json.dumps(CASTLE_ITEMS, ensure_ascii=False),
        "item_descriptions": json.dumps(CASTLE_ITEM_DESCRIPTIONS, ensure_ascii=False),
        "state_flags": json.dumps(CASTLE_STATE_FLAGS, ensure_ascii=False),
        "unlocked_exits": json.dumps([], ensure_ascii=False),
        "combat_zones": json.dumps(CASTLE_ZONES, ensure_ascii=False),
        "combat_triggers": json.dumps({}, ensure_ascii=False),
        "npc_roles": json.dumps({"Лудвиг": "привратник; глухой, общается жестами и записками; ладонью по камню определяет вибрацию в башне"}, ensure_ascii=False),
    }))
    lines.append(_upsert_location(db, "Корабль", {
        "description": SHIP_DESCRIPTION,
        "arrival_hook": SHIP_ARRIVAL_HOOK,
        "connections": json.dumps(["Пристань"], ensure_ascii=False),
        "exit_aliases": json.dumps({"Пристань": ["пристань", "берег", "на берег"]}, ensure_ascii=False),
        "npcs_present": json.dumps(["Боцман Хаген", "Матрос Сив"], ensure_ascii=False),
        "items_available": json.dumps(SHIP_ITEMS, ensure_ascii=False),
        "item_descriptions": json.dumps(SHIP_ITEM_DESCRIPTIONS, ensure_ascii=False),
        "state_flags": json.dumps(SHIP_STATE_FLAGS, ensure_ascii=False),
        "unlocked_exits": json.dumps([], ensure_ascii=False),
        "npc_roles": json.dumps({
            "Боцман Хаген": "боцман корабля Рагнара Вейла; чинит снасти у борта, следит за грузом",
            "Матрос Сив": "матрос корабля Рагнара Вейла; помогает боцману, молчалива и настороженна к чужим",
        }, ensure_ascii=False),
    }))

    row = db.execute(
        "SELECT knowledge FROM npcs WHERE campaign_id=? AND name='Лудвиг'",
        (CAMPAIGN_ID,),
    ).fetchone()
    if row is not None:
        try:
            knowledge = json.loads(row[0] or "[]")
        except (TypeError, json.JSONDecodeError):
            knowledge = []
        added = [item for item in LUDWIG_KNOWLEDGE_ADD if item not in knowledge]
        if added:
            knowledge.extend(added)
            db.execute(
                "UPDATE npcs SET knowledge=? WHERE campaign_id=? AND name='Лудвиг'",
                (json.dumps(knowledge, ensure_ascii=False), CAMPAIGN_ID),
            )
            lines.append(f"Ludwig knowledge +{len(added)}")

    row = db.execute(
        "SELECT personality FROM npcs WHERE campaign_id=? AND name='Эдда'",
        (CAMPAIGN_ID,),
    ).fetchone()
    if row is not None and EDDA_PERSONALITY_OLD in (row[0] or ""):
        db.execute(
            "UPDATE npcs SET personality=? WHERE campaign_id=? AND name='Эдда'",
            ((row[0] or "").replace(EDDA_PERSONALITY_OLD, EDDA_PERSONALITY_NEW), CAMPAIGN_ID),
        )
        lines.append("Edda deflection habit rationed in personality")
    return lines


def cleanup_campaign(db: sqlite3.Connection) -> list[str]:
    lines = []
    # Duplicate quests from the herb greeting (ids 1-3) and paraphrased
    # castle assignments (5, 6; earliest Edda quest 4 and Ludwig's 7 stay).
    cur = db.execute(
        "DELETE FROM campaign_quests WHERE campaign_id=? AND id IN (1,2,3,5,6)",
        (CAMPAIGN_ID,),
    )
    if cur.rowcount:
        lines.append(f"deleted duplicate quests x{cur.rowcount}")
    cur = db.execute(
        "DELETE FROM campaign_world_facts WHERE campaign_id=? AND id IN (4,5,7,13,14)",
        (CAMPAIGN_ID,),
    )
    if cur.rowcount:
        lines.append(f"deleted duplicate journal facts x{cur.rowcount}")

    # Trade offers: ensure cp columns exist, reprice Edda herbs to the
    # quoted 3 медяка, supersede duplicate pending offers (keep min id).
    offer_cols = {row[1] for row in db.execute("PRAGMA table_info(trade_offers)").fetchall()}
    if "price_cp" not in offer_cols:
        db.execute("ALTER TABLE trade_offers ADD COLUMN price_cp INTEGER")
    if "base_price_cp" not in offer_cols:
        db.execute("ALTER TABLE trade_offers ADD COLUMN base_price_cp INTEGER")
        db.execute("UPDATE trade_offers SET base_price_cp=base_price_gp*100 WHERE base_price_cp IS NULL")
    if "price_cp" not in offer_cols:
        db.execute("UPDATE trade_offers SET price_cp=price_gp*100 WHERE price_cp IS NULL")
    db.execute(
        """UPDATE trade_offers SET price_cp=3, base_price_cp=3, price_gp=1
           WHERE npc_name='Эдда' AND item_name IN ('Подорожник (пучок)', 'Зверобой (пучок)')"""
    )
    rows = db.execute(
        """SELECT id, vk_user_id, character_id, npc_name, item_name FROM trade_offers
           WHERE status='pending' ORDER BY id"""
    ).fetchall()
    seen: set[tuple] = set()
    superseded = 0
    for offer_id, vk_user, char_id, npc, item in rows:
        key = (vk_user, char_id, npc.casefold(), item.casefold())
        if key in seen:
            db.execute("UPDATE trade_offers SET status='superseded' WHERE id=?", (offer_id,))
            superseded += 1
        else:
            seen.add(key)
    if superseded:
        lines.append(f"superseded duplicate pending offers x{superseded}")

    # Refund the herb overcharge: two purchases billed 1 зм instead of
    # the quoted 3 медяка (ledger ids 2-3, Мефисто, character 7).
    ledger_cols = {row[1] for row in db.execute("PRAGMA table_info(trade_ledger)").fetchall()}
    if "amount_cp" not in ledger_cols:
        db.execute("ALTER TABLE trade_ledger ADD COLUMN amount_cp INTEGER")
    refund_cp = 0
    for ledger_id, amount_gp in db.execute(
        "SELECT id, amount_gp FROM trade_ledger WHERE id IN (2,3) AND campaign_id=?",
        (CAMPAIGN_ID,),
    ).fetchall():
        # Idempotent: only a still-bugged 1-золотой charge refunds the
        # difference; an already-repriced row (amount_gp=0) is a no-op.
        if int(amount_gp) > 0:
            refund_cp += int(amount_gp) * 100 - 3
        db.execute(
            "UPDATE trade_ledger SET amount_gp=0, amount_cp=3 WHERE id=?", (ledger_id,),
        )
        lines.append(f"ledger #{ledger_id} repriced to 3 медяка")
    if refund_cp:
        row = db.execute(
            "SELECT state_json FROM campaign_character_states WHERE campaign_id=? AND character_id=7",
            (CAMPAIGN_ID,),
        ).fetchone()
        if row is not None:
            state = json.loads(row[0])
            # Only refund if the bugged purchases are still in this state.
            bought = {
                str(i.get("name", "")).casefold()
                for i in (state.get("purchased_inventory") or [])
                if isinstance(i, dict)
            }
            if "подорожник (пучок)" in bought and "зверобой (пучок)" in bought:
                total_cp = int(state.get("gold") or 0) * 100 + int(state.get("gold_cp") or 0) + refund_cp
                state["gold"], state["gold_cp"] = divmod(total_cp, 100)
                db.execute(
                    "UPDATE campaign_character_states SET state_json=?, updated_at=CURRENT_TIMESTAMP WHERE campaign_id=? AND character_id=7",
                    (json.dumps(state, ensure_ascii=False), CAMPAIGN_ID),
                )
                lines.append(f"refunded {refund_cp} cp to Мефисто (gold={state['gold']}, gold_cp={state['gold_cp']})")
        db.execute(
            "UPDATE campaign_world_facts SET fact=replace(fact, 'за 1 зм.', 'за 3 медяка.') WHERE campaign_id=? AND id IN (11,12)",
            (CAMPAIGN_ID,),
        )

    # Stale undated pending checks (pre-TTL rows) are dropped; the TTL
    # in main.get_pending_check governs everything created afterwards.
    cols = {row[1] for row in db.execute("PRAGMA table_info(pending_checks)").fetchall()}
    if "created_at" not in cols:
        db.execute("ALTER TABLE pending_checks ADD COLUMN created_at DATETIME")
    cur = db.execute("DELETE FROM pending_checks WHERE created_at IS NULL")
    if cur.rowcount:
        lines.append(f"deleted stale undated pending checks x{cur.rowcount}")
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description="Enrich castle/ship locations and clean playtest debris")
    parser.add_argument("--realmai-db", default=str(ROOT / "data" / "realmai.db"))
    parser.add_argument("--campaign-db", default=str(ROOT / "campaign.db"))
    parser.add_argument("--dry-run", action="store_true", help="Report only, roll back")
    args = parser.parse_args()

    for label, path in (("realmai", args.realmai_db), ("campaign", args.campaign_db)):
        if not Path(path).is_file():
            print(f"Database not found ({label}): {path}", file=sys.stderr)
            return 1

    lines: list[str] = []
    realm = sqlite3.connect(args.realmai_db)
    try:
        lines += enrich_realmai(realm)
        camp = sqlite3.connect(args.campaign_db)
        try:
            lines += cleanup_campaign(camp)
            if args.dry_run:
                camp.rollback()
                realm.rollback()
            else:
                camp.commit()
                realm.commit()
        except Exception:
            camp.rollback()
            realm.rollback()
            raise
        finally:
            camp.close()
    finally:
        realm.close()
    for line in lines:
        print(line)
    print("dry-run: no changes written" if args.dry_run else "enrichment committed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
