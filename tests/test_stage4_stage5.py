"""Stage 4/5 + remaining P2 coverage: spell slots on level-up, initiative
single-source, legendary actions in round 1, explicit search checks for
traps/secrets, typed fact journal, model-outage turn queue, backup
restore, AI metrics/cache, and campaign.db schema/orphan audit.
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import characters


def _hero_data(**overrides):
    data = {
        "name": "Герой",
        "level": 3,
        "class": "Волшебник",
        "hit_dice": "3d6",
        "constitution": 12,
        "experience": 900,
        "max_hp": "20",
        "hp": "20",
        "armor_class": "12",
        "game_state": {
            "current_hp": 20,
            "max_hp": 20,
            "gold": 30,
            "extra_inventory": [],
            "spell_slots": [4, 2],
            "used_slots": [4, 1],
            "hit_dice_used": {},
        },
    }
    data.update(overrides)
    return data


class _DbTestCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp.name) / "campaign.db")
        self.patches = [
            patch("app.characters.DB_PATH", self.db_path),
            patch("app.economy.DB_PATH", self.db_path),
            patch("app.party.DB_PATH", self.db_path),
            patch("app.world.DB_PATH", self.db_path),
        ]
        for item in self.patches:
            item.start()
        from app import economy, party, world

        self.world = world
        self.economy = economy
        characters.init_characters()
        characters.init_active_characters()
        party.init_party()
        economy.init_economy()
        world.init_world_facts()
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                """INSERT INTO characters (id, vk_user_id, name, data, pdf_hash, active)
                   VALUES (1, 100, 'Герой', ?, 'hash', 1)""",
                (json.dumps(_hero_data(), ensure_ascii=False),),
            )
        from app.campaign_memory import bind_peer_to_campaign

        bind_peer_to_campaign(9001, "campaign-a", self.db_path)
        self.assertTrue(characters.select_character(100, 1, peer_id=9001))

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()


class SpellSlotsLevelUpTests(_DbTestCase):
    def test_level_up_refreshes_list_slots_and_keeps_spent(self):
        ok, message = characters.adjust_experience(100, 1, 1800, peer_id=9001)
        self.assertTrue(ok, message)
        active = characters.get_active_character(100, peer_id=9001)
        state = active["data"]["game_state"]
        self.assertEqual(active["data"]["level"], 4)
        self.assertEqual(state["spell_slots"], [4, 3])  # wizard 3 -> 4
        self.assertEqual(state["used_slots"], [4, 1])   # spent stays spent
        self.assertEqual(state["max_hp"], 25)           # d6 avg 4 + CON 1

    def test_dict_slots_form(self):
        state = {
            "spell_slots_max": {1: 4, 2: 2},
            "spell_slots_remaining": {1: 0, 2: 1},
        }
        changed = characters._apply_spell_slots_for_level(state, "wizard", 4)
        self.assertTrue(changed)
        self.assertEqual(state["spell_slots_max"], {"1": 4, "2": 3})
        self.assertEqual(state["spell_slots_remaining"], {"1": 0, "2": 2})

    def test_warlock_pact_list_form(self):
        state = {"spell_slots": [2], "used_slots": [2]}
        changed = characters._apply_spell_slots_for_level(state, "колдун", 11)
        self.assertTrue(changed)
        self.assertEqual(state["spell_slots"], [3])
        self.assertEqual(state["used_slots"], [2])

    def test_unknown_class_leaves_slots_untouched(self):
        state = {"spell_slots": [2], "used_slots": [1]}
        changed = characters._apply_spell_slots_for_level(state, "Космонавт", 5)
        self.assertFalse(changed)
        self.assertEqual(state, {"spell_slots": [2], "used_slots": [1]})


class InitiativeConsistencyTests(_DbTestCase):
    def test_helper_resolves_all_import_paths(self):
        self.assertEqual(characters.initiative_bonus({"initiative": "+3"}), 3)
        self.assertEqual(characters.initiative_bonus({"initiative": -1}), -1)
        # Older PDF sheets: initiative only in the raw form widget.
        self.assertEqual(
            characters.initiative_bonus({"fields": {"text_13wrft": "+2"}}), 2
        )
        self.assertIsNone(characters.initiative_bonus({}))
        self.assertIsNone(characters.initiative_bonus({"initiative": "abc"}))

    def test_combat_builder_uses_field_widget_initiative(self):
        from app import vk_combat

        member = {
            "id": 1, "user_id": 100, "name": "Герой",
            "data": {
                "race": "human", "class": "fighter", "level": "3",
                "strength": "16", "dexterity": "12", "constitution": "14",
                "intelligence": "10", "wisdom": "10", "charisma": "10",
                "hp": "20", "max_hp": "20", "armor_class": "15",
                "fields": {"text_13wrft": "+5"},
            },
        }
        with patch.object(vk_combat.characters, "get_game_state",
                          return_value={"current_hp": 20, "max_hp": 20}), \
             patch.object(vk_combat.characters, "update_character_data"):
            character, _, _, _ = vk_combat._build_player_character(member)
        self.assertEqual(character.initiative_bonus, 5)

    def test_panel_detail_and_save_use_same_initiative(self):
        import admin_server

        detail = admin_server.get_player_character_detail(1)
        self.assertEqual(detail["initiative"], "")  # hero fixture has none
        admin_server.update_player_character(1, {"initiative": "+4"})
        detail = admin_server.get_player_character_detail(1)
        self.assertEqual(detail["initiative"], "+4")
        row = characters.get_character(100, 1)
        data = json.loads(row[2])
        self.assertEqual(data["initiative"], "+4")
        self.assertEqual(characters.initiative_bonus(data), 4)


class LegendaryRoundOneTests(unittest.TestCase):
    def _combatants(self):
        from engine.character import (
            Ability, AbilityScores, Character, CharacterClass, Race, Size,
        )
        from engine.combat import Combatant, CombatSide
        from engine.inventory import create_inventory
        from engine.npc_library import get_archetype

        def make(name, side, hp, stat_block=None):
            character = Character(
                name=name, race=Race.HUMAN, char_class=CharacterClass.FIGHTER,
                level=5,
                ability_scores=AbilityScores(STR=16, DEX=14, CON=14, INT=10, WIS=10, CHA=10),
                hp=hp, max_hp=40, ac=15, speed=30, proficiency_bonus=3,
                saving_throw_proficiencies=(Ability.STR, Ability.CON),
                hit_die="d10", size=Size.MEDIUM,
            )
            return Combatant(
                name=name, side=side, character=character,
                inventory=create_inventory(), stat_block=stat_block,
            )

        boss_block = get_archetype("generic_boss")
        hero = make("Магнус", CombatSide.PLAYER, 30)
        boss = make("Босс", CombatSide.ENEMY, 40, stat_block=boss_block)
        return hero, boss, boss_block

    def test_boss_starts_round_one_with_legendary_points(self):
        from engine.combat import start_combat

        hero, boss, block = self._combatants()
        with patch("engine.combat.roll", return_value=SimpleNamespace(total=10)):
            start_combat([hero, boss])
        self.assertEqual(
            boss.legendary_points_remaining, block.legendary_points_per_round
        )
        self.assertGreater(boss.legendary_points_remaining, 0)

    def test_picker_prefers_cost_one_until_desperate(self):
        from engine.npc_ai.legendary import _pick_legendary

        _hero, boss, block = self._combatants()
        boss.legendary_points_remaining = block.legendary_points_per_round
        chosen = _pick_legendary(block.legendary_actions, boss)
        self.assertEqual(chosen.cost, 1)
        boss.character.hp = 4  # below 30%: desperation cost-3
        chosen = _pick_legendary(block.legendary_actions, boss)
        self.assertEqual(chosen.cost, 3)

    def test_legendary_action_fires_before_boss_first_turn(self):
        from engine.combat import start_combat
        from engine.npc_ai.legendary import maybe_spend_legendary_action

        hero, boss, block = self._combatants()
        with patch("engine.combat.roll", return_value=SimpleNamespace(total=10)):
            state = start_combat([hero, boss])
        hp_before = hero.character.hp
        summary = maybe_spend_legendary_action(state, boss, hero)
        self.assertIsNotNone(summary)
        self.assertEqual(
            boss.legendary_points_remaining,
            block.legendary_points_per_round - 1,
        )
        self.assertLess(hero.character.hp, hp_before)


class DamagePromptTests(unittest.TestCase):
    def test_damage_type_names_are_russian(self):
        from app import vk_combat
        from engine.inventory import DamageType

        self.assertEqual(vk_combat._damage_type_ru(DamageType.SLASHING), "режущего")
        self.assertEqual(vk_combat._damage_type_ru(DamageType.FIRE), "огненного")
        self.assertEqual(vk_combat._damage_type_ru("cold"), "холодного")
        self.assertEqual(vk_combat._damage_type_ru(None), "")
    def test_physical_damage_total_bounds_and_hint(self):
        from app import vk_combat

        vk_combat._validate_physical_damage_total(8, "1d8")
        vk_combat._validate_physical_damage_total(14, "2d8+2")
        vk_combat._validate_physical_damage_total(5, "")  # unknown expr: skip
        with self.assertRaisesRegex(ValueError, "модификатор характеристики бот прибавит сам"):
            vk_combat._validate_physical_damage_total(11, "1d8")
        with self.assertRaises(ValueError):
            vk_combat._validate_physical_damage_total(0, "1d8")


class TrapSecretSearchTests(unittest.TestCase):
    def _location(self):
        from world.location import Location

        return Location(
            name="Подвал",
            description="Тёмный подвал.",
            state_flags={
                "trap:Натяжная проволока:armed": True,
                "trap:Натяжная проволока:discovered": False,
                "secret:Тайник под плитой:found": False,
            },
        )

    def test_hidden_until_successful_search(self):
        from world.interactions import (
            describe_interactables, get_interactable_names, resolve_search,
        )

        location = self._location()
        self.assertEqual(get_interactable_names(location), [])
        self.assertEqual(describe_interactables(location), [])

        failed = resolve_search(location, success=False, actor_name="Магнус")
        self.assertIn("ничего не находит", failed.summary)
        self.assertFalse(location.state_flags["trap:Натяжная проволока:discovered"])

        found = resolve_search(location, success=True, actor_name="Магнус")
        self.assertIn("ловушка", found.summary)
        self.assertTrue(location.state_flags["trap:Натяжная проволока:discovered"])
        self.assertTrue(location.state_flags["secret:Тайник под плитой:found"])
        self.assertEqual(len(get_interactable_names(location)), 2)
        self.assertTrue(any("Ловушка" in line for line in describe_interactables(location)))

        again = resolve_search(location, success=True, actor_name="Магнус")
        self.assertIn("ничего нового", again.summary)

    def test_disarm_requires_discovery(self):
        from world.interactions import interact_with_object

        location = self._location()
        blind = interact_with_object(
            location, target_name="Натяжная проволока",
            raw_input="Я хочу обезвредить ловушку", actor_name="Магнус",
        )
        self.assertIn("не замечает", blind.summary)
        location.state_flags["trap:Натяжная проволока:discovered"] = True
        disarmed = interact_with_object(
            location, target_name="Натяжная проволока",
            raw_input="Я обезвреживаю ловушку", actor_name="Магнус",
        )
        self.assertIn("обезвреживает", disarmed.summary)
        self.assertTrue(location.state_flags["trap:Натяжная проволока:disarmed"])
        self.assertFalse(location.state_flags["trap:Натяжная проволока:armed"])

    def test_pipeline_search_is_an_explicit_check(self):
        from ai.models import InterpretedAction
        from bot.pipeline.resolve import ResolveSideChannel, resolve_search_action
        from engine.validators import ActionType

        location = self._location()
        action = InterpretedAction(
            action_type=ActionType.SEARCH,
            actor_name="Магнус",
            target_name="комната",
            raw_input="I search the room for traps",
        )
        session = SimpleNamespace(
            characters={"u": SimpleNamespace(name="Магнус")}, combat_state=None
        )
        side = ResolveSideChannel()
        fake_check = SimpleNamespace(
            total=18, dc=12, outcome=SimpleNamespace(value="success")
        )
        with patch("bot.pipeline.resolve.roll_check", return_value=fake_check), \
             patch("bot.pipeline.resolve.compute_skill_modifier", return_value=5), \
             patch("bot.pipeline.resolve.compute_skill_check_dc", return_value=12):
            outcome = resolve_search_action(
                action=action, actor_name="Магнус", location=location,
                session=session, side=side,
            )
        self.assertIn("ловушка", outcome.summary)
        self.assertTrue(location.state_flags["trap:Натяжная проволока:discovered"])
        self.assertEqual(len(side.pending_dice_embeds), 1)

        location2 = self._location()
        fake_fail = SimpleNamespace(
            total=3, dc=12, outcome=SimpleNamespace(value="failure")
        )
        with patch("bot.pipeline.resolve.roll_check", return_value=fake_fail), \
             patch("bot.pipeline.resolve.compute_skill_modifier", return_value=5), \
             patch("bot.pipeline.resolve.compute_skill_check_dc", return_value=12):
            outcome = resolve_search_action(
                action=action, actor_name="Магнус", location=location2,
                session=session, side=ResolveSideChannel(),
            )
        self.assertIn("ничего не находит", outcome.summary)
        self.assertFalse(location2.state_flags["trap:Натяжная проволока:discovered"])


class JournalTests(_DbTestCase):
    def test_typed_journal_and_purchase_hook(self):
        import admin_server

        self.world.add_journal_entry(9001, "лут", "Найден серебряный ключ")
        self.world.add_journal_entry(9001, "слухи", "В городе неспокойно")
        self.world.add_journal_entry(9001, "quest", "Довести караван до переправы")
        with self.assertRaisesRegex(ValueError, "Неизвестная категория"):
            self.world.add_journal_entry(9001, "погода", "Дождь")

        loot = self.world.list_journal_entries(9001, "loot")
        self.assertEqual([e["fact"] for e in loot], ["Найден серебряный ключ"])
        formatted = self.world.format_journal_entries(9001)
        for heading in ("Торговля", "Лут", "Слух", "Квест"):
            if heading != "Торговля":
                self.assertIn(heading, formatted)

        offer_id = self.economy.create_offer(
            100, 1, "Торговец А", "Факел", 4, peer_id=9001
        )
        ok, message = self.economy.purchase(100, 1, offer_id, peer_id=9001)
        self.assertTrue(ok, message)
        trade = self.world.list_journal_entries(9001, "торговля")
        self.assertTrue(any("Факел" in e["fact"] for e in trade))

        facts = admin_server._campaign_facts("campaign-a")
        self.assertTrue(any("Факел" in f["fact"] for f in facts))
        self.assertEqual(admin_server._campaign_facts("campaign-other"), [])


class TurnQueueTests(_DbTestCase):
    def test_fifo_queue_and_drain(self):
        import main
        from app import turn_queue

        first = turn_queue.enqueue_turn(9001, 100, "Осматриваю таверну")
        second = turn_queue.enqueue_turn(9001, 100, "Иду к барной стойке")
        self.assertEqual(turn_queue.oldest_turn(9001, 100)["id"], first)
        self.assertEqual(turn_queue.queue_position(second, 9001, 100), 2)
        self.assertEqual(turn_queue.record_failure(first, "boom"), 1)

        sent = []
        answers = iter(["Ответ один", "Ответ два"])
        with patch.object(main, "ask_master", side_effect=lambda *a: next(answers)), \
             patch.object(main, "send_message", side_effect=lambda peer, text, keyboard=None: sent.append(text)), \
             patch.object(main, "save_history", lambda *a, **k: None), \
             patch.object(main.characters, "get_active_character", return_value=None):
            flushed = main.drain_turn_queue(100, 9001)
        self.assertEqual(flushed, 2)
        self.assertEqual(turn_queue.list_turns(9001, 100), [])
        self.assertTrue(any("Ответ один" in text for text in sent))

    def test_drain_keeps_turn_on_failure(self):
        import main
        from app import turn_queue

        turn_id = turn_queue.enqueue_turn(9001, 100, "Пробую ещё раз")
        with patch.object(main, "ask_master", side_effect=RuntimeError("down")):
            flushed = main.drain_turn_queue(100, 9001)
        self.assertEqual(flushed, 0)
        remaining = turn_queue.list_turns(9001, 100)
        self.assertEqual([e["id"] for e in remaining], [turn_id])
        self.assertEqual(remaining[0]["attempts"], 1)
        with self.assertRaises(ValueError):
            turn_queue.enqueue_turn(9001, 100, "   ")


class BackupRestoreTests(unittest.TestCase):
    def _db(self, path, value):
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE sample (value TEXT NOT NULL)")
            db.execute("INSERT INTO sample VALUES (?)", (value,))

    def test_restore_roundtrip_with_safety_copy(self):
        from scripts.backup_databases import backup_databases, restore_databases

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vk_db, realmai_db = root / "campaign.db", root / "realmai.db"
            self._db(vk_db, "vk-1")
            self._db(realmai_db, "realmai-1")
            result = backup_databases(
                vk_db, realmai_db, output_dir=root / "backups", timestamp="t1"
            )
            with sqlite3.connect(vk_db) as db:
                db.execute("UPDATE sample SET value = 'vk-2'")
            restored = restore_databases(
                Path(result["backup_dir"]),
                vk_db=vk_db, realmai_db=realmai_db,
                output_dir=root / "backups", timestamp="r1",
            )
            with sqlite3.connect(vk_db) as db:
                self.assertEqual(db.execute("SELECT value FROM sample").fetchone(), ("vk-1",))
            safety = Path(restored["safety_backup_dir"])
            with sqlite3.connect(safety / "campaign.db") as db:
                self.assertEqual(db.execute("SELECT value FROM sample").fetchone(), ("vk-2",))

    def test_restore_refuses_corrupt_backup(self):
        from scripts.backup_databases import backup_databases, restore_databases

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vk_db, realmai_db = root / "campaign.db", root / "realmai.db"
            self._db(vk_db, "vk-1")
            self._db(realmai_db, "realmai-1")
            result = backup_databases(
                vk_db, realmai_db, output_dir=root / "backups", timestamp="t1"
            )
            (Path(result["backup_dir"]) / "campaign.db").write_bytes(b"not sqlite")
            with self.assertRaises(RuntimeError):
                restore_databases(
                    Path(result["backup_dir"]),
                    vk_db=vk_db, realmai_db=realmai_db, output_dir=root / "b2",
                )
            with sqlite3.connect(vk_db) as db:
                self.assertEqual(db.execute("SELECT value FROM sample").fetchone(), ("vk-1",))


class AiReliabilityTests(unittest.TestCase):
    def test_identical_requests_are_cached_and_counted(self):
        import httpx

        from ai.client import AIClient, get_ai_metrics

        before = get_ai_metrics()

        class FakeResponse:
            text = ""

            def raise_for_status(self):
                return None

            def json(self):
                return {
                    "message": {"role": "assistant", "content": "Текст ответа", "thinking": ""},
                    "done_reason": "stop",
                    "prompt_eval_count": 1,
                    "eval_count": 1,
                }

        with patch("ai.client.httpx.Client") as http_client_cls, \
             patch("ai.client.load_provider_settings", return_value={
                 "provider": "ollama", "model": "qwen3.5:4b",
                 "base_url": "http://localhost:11434",
             }), patch.dict("os.environ", {"REALM_LLM_CACHE_TTL_SECONDS": "300"}):
            http_client = http_client_cls.return_value
            http_client.post.return_value = FakeResponse()
            client = AIClient()
            messages = [{"role": "user", "content": "Привет"}]
            self.assertEqual(client.chat_text("", messages), "Текст ответа")
            self.assertEqual(client.chat_text("", messages), "Текст ответа")
            self.assertEqual(http_client.post.call_count, 1)

        after = get_ai_metrics()
        self.assertEqual(after["calls"] - before["calls"], 1)
        self.assertGreaterEqual(after["cache_hits"] - before["cache_hits"], 1)
        self.assertIsNotNone(after["avg_elapsed_s"])

    def test_provider_failure_is_counted(self):
        import httpx

        from ai.client import AIClient, AIProviderUnavailableError, get_ai_metrics

        before = get_ai_metrics()
        with patch("ai.client.httpx.Client") as http_client_cls, \
             patch("ai.client.load_provider_settings", return_value={
                 "provider": "ollama", "model": "qwen3.5:4b",
                 "base_url": "http://localhost:11434",
             }):
            http_client_cls.return_value.post.side_effect = httpx.ConnectError("down")
            with self.assertRaises(AIProviderUnavailableError):
                AIClient().chat_text("", [{"role": "user", "content": "Привет"}])
        after = get_ai_metrics()
        self.assertEqual(after["failures"] - before["failures"], 1)
        self.assertIsNotNone(after["last_error"])


class SchemaAuditTests(_DbTestCase):
    def test_schema_stamp_orphan_audit_and_backup_copy(self):
        from scripts.backup_databases import backup_database

        with sqlite3.connect(self.db_path) as db:
            db.execute(
                "INSERT INTO character_wallets(character_id, vk_user_id, balance_gp) "
                "VALUES (9999, 100, 5)"
            )
            indexes = {
                row[0] for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                )
            }
        self.assertIn("ix_trade_ledger_campaign_character", indexes)
        self.assertIn("ix_character_inventory_character", indexes)

        report = characters.audit_character_db(self.db_path)
        self.assertEqual(report["schema_version"], str(characters.SCHEMA_VERSION))
        self.assertEqual(report["orphans"]["character_wallets"], 1)
        self.assertFalse(report["ok"])

        backup_path = str(Path(self.temp.name) / "backup-copy.db")
        backup_database(self.db_path, backup_path)
        copy_report = characters.audit_character_db(backup_path)
        self.assertEqual(copy_report["orphans"]["character_wallets"], 1)
        self.assertEqual(copy_report["schema_version"], str(characters.SCHEMA_VERSION))


class EnemyFirstCombatStatusTests(unittest.TestCase):
    """Playtest finding: a restored/enemy-first combat must not soft-lock."""

    def _state(self):
        from engine.character import (
            Ability, AbilityScores, Character, CharacterClass, Race, Size,
        )
        from engine.combat import Combatant, CombatSide, CombatState
        from engine.inventory import create_inventory
        from engine.npc_library import get_archetype

        def make(name, side, hp, ac, stat_block=None, initiative=10):
            character = Character(
                name=name, race=Race.HUMAN, char_class=CharacterClass.FIGHTER,
                level=3,
                ability_scores=AbilityScores(STR=16, DEX=14, CON=14, INT=10, WIS=10, CHA=10),
                hp=hp, max_hp=hp, ac=ac, speed=30, proficiency_bonus=2,
                saving_throw_proficiencies=(Ability.STR, Ability.CON),
                hit_die="d10", size=Size.MEDIUM,
            )
            combatant = Combatant(
                name=name, side=side, character=character,
                inventory=create_inventory(), stat_block=stat_block,
            )
            combatant.initiative = initiative
            return combatant

        goblin = make("Гоблин", CombatSide.ENEMY, 7, 15,
                      stat_block=get_archetype("goblin"), initiative=20)
        hero = make("Магнус", CombatSide.PLAYER, 28, 16, initiative=12)
        state = CombatState(
            combatants=[goblin, hero], round_number=1, current_turn_index=0,
        )
        state.is_active = True
        return state

    def test_status_advances_enemy_turn_with_russian_summary(self):
        from app import vk_combat
        from engine.combat import CombatSide, get_current_combatant
        from engine.dice import RollOutcome

        state = self._state()
        session = SimpleNamespace(combat_state=state, current_location=None)
        miss = SimpleNamespace(
            total=1, rolls=[1], margin=-15, outcome=RollOutcome.CRITICAL_FAILURE
        )
        with patch.object(vk_combat, "_combat_state",
                          return_value=(SimpleNamespace(), session, state)), \
             patch.object(vk_combat, "_persist", lambda *a, **k: None), \
             patch.object(vk_combat.party, "get_party", return_value=[]), \
             patch("engine.combat.roll_check", return_value=miss):
            text = vk_combat.combat_status(9001)
        self.assertEqual(get_current_combatant(state).side, CombatSide.PLAYER)
        self.assertTrue("промахивается" in text or "попадает по" in text,
                        f"expected a Russian NPC summary, got: {text[:200]}")
        for french in (" rate ", "touche", "avec", "dégâts"):
            self.assertNotIn(french, text)


class SessionPartyHydrationTests(unittest.TestCase):
    """Playtest finding: DB-loaded VK sessions must contain PC characters."""

    def test_session_load_populates_party_characters(self):
        import db.database as db_database
        from app import party
        from app.campaign_memory import bind_peer_to_campaign
        from app.realm_service import RealmVKService

        with tempfile.TemporaryDirectory() as tmp:
            vk_db = str(Path(tmp) / "campaign.db")
            realm_db = Path(tmp) / "realmai.db"
            patches = [
                patch.object(characters, "DB_PATH", vk_db),
                patch.object(party, "DB_PATH", vk_db),
                patch.object(db_database, "DB_PATH", realm_db),
            ]
            for item in patches:
                item.start()
            try:
                characters.init_characters()
                characters.init_active_characters()
                party.init_party()
                data = _hero_data()
                data["race"] = "human"
                data["class"] = "fighter"
                data.update({
                    "strength": 16, "dexterity": 12, "intelligence": 10,
                    "wisdom": 12, "charisma": 10,
                })
                with sqlite3.connect(vk_db) as db:
                    db.execute(
                        """INSERT INTO characters
                           (id, vk_user_id, name, data, pdf_hash, active)
                           VALUES (1, 100, 'Герой', ?, 'hash', 1)""",
                        (json.dumps(data, ensure_ascii=False),),
                    )
                service = RealmVKService()
                with service.db_factory() as db:
                    from db.repositories.campaign_repo import CampaignRepository
                    from world.campaign import Campaign

                    campaign = Campaign(name="Тестовая")
                    CampaignRepository(db).save(campaign)
                    db.commit()
                bind_peer_to_campaign(9001, campaign.id, vk_db)
                self.assertTrue(characters.select_character(100, 1, peer_id=9001))
                party.register_member(9001, 100)

                session = service._load_or_create_session(9001)
                names = [char.name for char in session.characters.values()]
                self.assertEqual(names, ["Герой"])
                from bot.pipeline.resolve import _find_actor_character

                self.assertIsNotNone(_find_actor_character("Герой", session))
            finally:
                for item in reversed(patches):
                    item.stop()


class DialogueJournalTests(_DbTestCase):
    """Playtest finding: NPC revelations never reached the fact journal."""

    def test_reveals_are_journalled_by_category_with_dedup(self):
        from app.realm_service import _journal_npc_dialogue

        written = _journal_npc_dialogue(
            9001, "староста",
            ["Нужно найти пропавшего брата в подвалах", "Город боится призраков"],
            dialogue="",
        )
        self.assertEqual(written, 2)
        quests = self.world.list_journal_entries(9001, "квест")
        rumors = self.world.list_journal_entries(9001, "слух")
        self.assertTrue(any("подвалах" in e["fact"] for e in quests))
        self.assertTrue(any("призраков" in e["fact"] for e in rumors))
        # Identical repeat conversation does not duplicate entries.
        self.assertEqual(_journal_npc_dialogue(
            9001, "староста",
            ["Нужно найти пропавшего брата в подвалах"], dialogue="",
        ), 0)

    def test_reveals_never_shown_to_player_are_not_journalled(self):
        from app.realm_service import _journal_npc_dialogue

        written = _journal_npc_dialogue(
            9001, "староста",
            [
                "Принеси раненому принцу корни, выращенные из пепла короны",
                "Найди тайный путь под старым мостом к руинам замка",
            ],
            dialogue=(
                "Принц отчаянно просит помощи и нуждается в корнях из "
                "пепла, чтобы удержать тень злодея."
            ),
        )
        self.assertEqual(written, 1)
        quests = self.world.list_journal_entries(9001, "квест")
        facts = [e["fact"] for e in quests]
        self.assertTrue(any("корн" in f for f in facts))
        self.assertFalse(any("мостом" in f for f in facts))

    def test_unaddressed_follow_up_is_routed_to_recent_npc(self):
        from app.realm_service import _address_follow_up_to_recent_npc

        elder = SimpleNamespace(
            name="староста", aliases=[], is_alive=True,
            dialogue_history=[SimpleNamespace(player_said="чем помочь?", npc_said="...")],
            location_name="Воронец",
        )
        session = SimpleNamespace(
            npcs={"староста": elder},
            current_location=SimpleNamespace(name="Воронец"),
        )
        routed = _address_follow_up_to_recent_npc(
            session, "Подождите, а где искать эти корни?"
        )
        self.assertTrue(routed.startswith("Спрашиваю староста напрямую:"))
        # Already addressed / no concrete question: untouched.
        self.assertEqual(
            _address_follow_up_to_recent_npc(session, "Спрашиваю старосту: где корни?"),
            "Спрашиваю старосту: где корни?",
        )
        self.assertEqual(
            _address_follow_up_to_recent_npc(session, "Осматриваюсь вокруг"),
            "Осматриваюсь вокруг",
        )

    def test_walk_to_talk_is_addressed_not_a_move(self):
        from app.realm_service import _address_follow_up_to_recent_npc

        # Movement playtest: «Иду к дому старосты поговорить с ним» was
        # classified MOVE and snapped to the town's only exit (Чёрный тракт).
        elder = SimpleNamespace(
            name="староста", aliases=[], is_alive=True,
            dialogue_history=[], location_name="Воронец",
        )
        session = SimpleNamespace(
            npcs={"староста": elder},
            current_location=SimpleNamespace(name="Воронец", npcs_present=["староста"]),
        )
        routed = _address_follow_up_to_recent_npc(
            session, "Иду к дому старосты поговорить с ним"
        )
        self.assertTrue(routed.startswith("Спрашиваю староста напрямую:"))
        # Pure movement without a talk verb stays a movement.
        self.assertEqual(
            _address_follow_up_to_recent_npc(session, "Иду к дому старосты"),
            "Иду к дому старосты",
        )

    def test_quest_entry_is_verbatim_spoken_sentence_with_status(self):
        from app.realm_service import _journal_npc_dialogue

        written = _journal_npc_dialogue(
            9001, "староста",
            ["Найди брата где-то в городе"],
            dialogue="Ветер воет. Найди пропавшего брата в подвалах у Рынка и приведи его сюда.",
        )
        self.assertEqual(written, 1)
        quests = self.world.list_journal_entries(9001, "квест")
        facts = [e["fact"] for e in quests]
        self.assertTrue(any("Найди пропавшего брата в подвалах у Рынка" in f for f in facts))
        self.assertTrue(any("статус: выдано" in f for f in facts))
        self.assertFalse(any("где-то в городе" in f for f in facts))

    def test_dialogue_fallback_requires_task_marker(self):
        from app.realm_service import _journal_npc_dialogue

        # A vague appeal («помощь нужна нам всем») is neither an
        # actionable quest nor lore — it must not journal at all.
        self.assertEqual(_journal_npc_dialogue(
            9001, "староста", [], "Помощь нужна нам всем, ветер зовёт тебя туда.",
        ), 0)
        self.assertEqual(self.world.list_journal_entries(9001, "квест"), [])
        self.assertEqual(_journal_npc_dialogue(
            9001, "староста", [], "Хорошая погода сегодня, не правда ли?",
        ), 0)
        # Lore-bearing dialogue without a task marker journals as a rumor.
        self.assertEqual(_journal_npc_dialogue(
            9001, "староста", [],
            "Люди исчезают в городе, словно их стерло в пустоте.",
        ), 1)
        rumors = self.world.list_journal_entries(9001, "слух")
        self.assertTrue(any("исчезают" in e["fact"] for e in rumors))

    def test_herb_greeting_is_not_a_quest_and_paraphrases_dedupe(self):
        from app.realm_service import _is_actionable_quest_text, _journal_npc_dialogue

        # Regression (2026-12-08): Edda's herb greeting contains «нужны»
        # and used to spawn a "quest" on every rephrasing.
        greeting = (
            "Привет, Мефисто, конечно есть свежие лечебные травы — "
            "подорожник и зверобой по три медяка за пучок, как раз сейчас они всем нужны."
        )
        self.assertFalse(_is_actionable_quest_text(greeting))
        self.assertFalse(_is_actionable_quest_text("Нового поручения, пока не разберёшься, не будет"))
        self.assertTrue(_is_actionable_quest_text(
            "Сходи к глухому привратнику Лудвигу в старый замок и проверь, что горит в окне башни."
        ))
        written = _journal_npc_dialogue(9001, "Эдда", [], greeting)
        # A pure greeting/price line journals nothing at all.
        written += _journal_npc_dialogue(
            9001, "Эдда", [],
            "Конечно, подорожник и зверобой по три медяка за пучок — вот, держи, сейчас они всем очень нужны.",
        )
        self.assertEqual(written, 0)
        self.assertEqual(self.world.list_journal_entries(9001, "квест"), [])
        first = _journal_npc_dialogue(
            9001, "Эдда", [],
            "Сходи к глухому привратнику Лудвигу в старый замок и проверь, что за свет горит в окне башни.",
        )
        second = _journal_npc_dialogue(
            9001, "Эдда", [],
            "Сходи к глухому привратнику Лудвигу к воротам замка и разберись, что он видел в ту ночь пожара.",
        )
        self.assertEqual((first, second), (1, 0))


class NpcQuestAgentTests(unittest.TestCase):
    """Starosta playtest: help-seeking players must leave with a task."""

    def _npc(self):
        from engine.character import AbilityScores, Race
        from world.npc import NPC, NPCDisposition

        return NPC(
            name="староста", race=Race.HUMAN,
            ability_scores=AbilityScores(STR=10, DEX=10, CON=10, INT=10, WIS=10, CHA=10),
            hp=10, max_hp=10, ac=10, disposition=NPCDisposition.FRIENDLY,
            personality="Медлительный, добрый, напуганный.",
            knowledge=["Люди исчезают в Воронце после полуночи"],
        )

    def _agent(self, responses):
        from ai.npc_agent import NPCAgent

        class FakeClient:
            def __init__(self):
                self._responses = iter(responses)
                self.calls = []

            def chat_json(self, model, messages, **kwargs):
                self.calls.append(messages)
                return next(self._responses)

        client = FakeClient()
        return NPCAgent(client), client

    def test_help_seeking_adds_task_required_instruction(self):
        agent, _client = self._agent([])
        npc = self._npc()
        help_msg = agent._build_user_message(
            npc, "Подхожу к старосте: что случилось и чем я могу помочь?", "Воронец"
        )
        self.assertIn("Task required", help_msg)
        calm_msg = agent._build_user_message(npc, "Привет, как дела?", "Воронец")
        self.assertNotIn("Task required", calm_msg)

    def test_retry_when_first_answer_has_no_task(self):
        agent, client = self._agent([
            {"dialogue": "Ветер шепчет о беде, земля вокруг Рынка изменила цвет.",
             "disposition_change": 0, "revealed_info": []},
            {"dialogue": "Люди исчезают после полуночи. Найди пропавшего брата Эдды в подвалах у Рынка.",
             "disposition_change": 1,
             "revealed_info": ["Найди пропавшего брата Эдды в подвалах у Рынка"]},
        ])
        response = agent.respond(
            self._npc(),
            "Что случилось в Воронце и чем я могу помочь?",
            "Воронец, пограничный город.", language="ru",
        )
        self.assertEqual(len(client.calls), 2)
        self.assertTrue(any("подвалах" in item for item in response.revealed_info))

    def test_no_retry_when_task_present_or_not_help_seeking(self):
        agent, client = self._agent([
            {"dialogue": "Нужно найти пропавшего брата в подвалах.",
             "disposition_change": 1,
             "revealed_info": ["Нужно найти пропавшего брата в подвалах"]},
        ])
        agent.respond(self._npc(), "Чем я могу помочь?", "Воронец", language="ru")
        self.assertEqual(len(client.calls), 1)

        agent, client = self._agent([
            {"dialogue": "Хорошая погода сегодня.", "disposition_change": 0,
             "revealed_info": []},
        ])
        agent.respond(self._npc(), "Привет, как дела?", "Воронец", language="ru")
        self.assertEqual(len(client.calls), 1)

    def test_concrete_question_adds_answer_instruction(self):
        agent, _client = self._agent([])
        msg = agent._build_user_message(
            self._npc(), "А где искать эти корни из пепла?", "Воронец"
        )
        self.assertIn("Answer the question concretely", msg)
        calm = agent._build_user_message(self._npc(), "Привет, как дела?", "Воронец")
        self.assertNotIn("Answer the question concretely", calm)

    def test_retry_when_answer_misses_concrete_question(self):
        agent, client = self._agent([
            {"dialogue": "Ветер воет о сером цвете стен и шуме чужбины.",
             "disposition_change": 0, "revealed_info": []},
            {"dialogue": "Корни из пепла растут у Чёрного тракта, за старыми дубами.",
             "disposition_change": 0, "revealed_info": []},
        ])
        response = agent.respond(
            self._npc(),
            "Подождите, а где искать эти корни из пепла?",
            "Воронец, пограничный город.", language="ru",
        )
        self.assertEqual(len(client.calls), 2)
        self.assertIn("корн", response.dialogue.casefold())


class NarratorCleanupTests(unittest.TestCase):
    """Movement/narrator playtest leaks must not reach the player."""

    def test_meta_leak_sentence_is_stripped(self):
        from app.realm_service import _clean_narrator_text

        cleaned = _clean_narrator_text(
            "Ветер воет над крышами.\nСейчас пока жди ответа, Гномыч."
        )
        self.assertNotIn("жди ответа", cleaned)
        self.assertIn("Ветер воет", cleaned)

    def test_mixed_script_name_is_repaired(self):
        from app.realm_service import _fix_mixed_script

        self.assertIn("Эдда", _fix_mixed_script("Травница Эdda стоит у двери"))
        self.assertEqual(_fix_mixed_script("Longsword"), "Longsword")

    def test_second_action_extracted_from_pending_reason(self):
        import main

        reason = (
            "Внимательное восприятие. Исходное действие игрока: "
            "Осматриваюсь вокруг и поднимаюсь на крепостную стену"
        )
        self.assertEqual(
            main._extract_second_action(reason),
            "Поднимаюсь на крепостную стену",
        )
        self.assertIsNone(
            main._extract_second_action("Проверка, назначенная мастером")
        )
        self.assertIsNone(
            main._extract_second_action(
                "Исходное действие игрока: Осматриваюсь вокруг"
            )
        )

    def test_movement_note_marks_intermediate_stop(self):
        from app.realm_service import _movement_progress_note

        session = SimpleNamespace(
            current_location=SimpleNamespace(name="Чёрный тракт")
        )
        result = SimpleNamespace(
            interpreted_action=SimpleNamespace(
                action_type=SimpleNamespace(value="move")
            )
        )
        note = _movement_progress_note(
            session, result, "Возвращаюсь по Чёрному тракту в Воронец",
            ["Воронец", "Чёрный тракт", "Каменный Зуб"],
        )
        self.assertIn("промежуточная", note)
        self.assertIn("Воронец", note)
        # Inflected destination («Каменного Зуба») is still recognised.
        inflected = _movement_progress_note(
            session, result, "Иду по Чёрному тракту в сторону Каменного Зуба",
            ["Воронец", "Чёрный тракт", "Каменный Зуб"],
        )
        self.assertIn("Каменный Зуб", inflected)
        # Arrived at the named destination: no note.
        session.current_location.name = "Воронец"
        self.assertEqual(
            _movement_progress_note(
                session, result, "Иду в Воронец",
                ["Воронец", "Чёрный тракт"],
            ),
            "",
        )


class FirstContactGreetingTests(unittest.TestCase):
    """Playtest finding: plain text must not fall into silent void."""

    def setUp(self):
        import main

        self._tmp = tempfile.TemporaryDirectory()
        self._db_patch = patch.object(
            main.characters, "DB_PATH", str(Path(self._tmp.name) / "campaign.db")
        )
        self._db_patch.start()
        main._first_contact_greeted.clear()

    def tearDown(self):
        import main

        main._first_contact_greeted.clear()
        self._db_patch.stop()
        self._tmp.cleanup()

    def test_greeting_sent_once_per_player_and_peer(self):
        import main

        sent = []
        with patch.object(main, "send_message", lambda peer, text, **k: sent.append(text)):
            self.assertTrue(main._maybe_greet_first_contact(42, 9001))
            self.assertFalse(main._maybe_greet_first_contact(42, 9001))
            self.assertTrue(main._maybe_greet_first_contact(43, 9001))
        self.assertEqual(len(sent), 2)
        self.assertIn("/мастер", sent[0])

    def test_greeting_not_repeated_after_process_restart(self):
        import main

        sent = []
        with patch.object(main, "send_message", lambda peer, text, **k: sent.append(text)):
            self.assertTrue(main._maybe_greet_first_contact(42, 9001))
            # Simulate a restart: only the persisted record survives.
            main._first_contact_greeted.clear()
            self.assertFalse(main._maybe_greet_first_contact(42, 9001))
        self.assertEqual(len(sent), 1)


class LocationCanonicalizationTests(unittest.TestCase):
    """Playtest finding: «Ворнец» (typo) must link to «Воронец», not a phantom."""

    def _repo(self):
        from db.database import get_engine, get_session_factory, init_db
        from db.repositories.campaign_repo import CampaignRepository
        from db.repositories.location_repo import LocationRepository
        from world.campaign import Campaign
        from world.location import Location

        engine = get_engine("sqlite:///:memory:")
        init_db(engine)
        factory = get_session_factory(engine)
        campaign = Campaign(name="Канвас")
        with factory() as db:
            CampaignRepository(db).save(campaign)
            db.commit()
            repo = LocationRepository(db)
            repo.upsert(Location(
                name="Воронец", description="Город.", connections=["Староста"],
            ), campaign.id)
            elder = Location(
                name="Староста", description="Дом старосты.", connections=["Ворнец"],
            )
            repo.upsert(elder, campaign.id)
            db.commit()
            return factory, campaign, elder

    def test_misspelled_exit_links_to_existing_place(self):
        from bot.world_navigation import (
            closest_existing_location_name, create_exit_stubs,
        )
        from db.repositories.location_repo import LocationRepository

        factory, campaign, elder = self._repo()
        campaign_id = campaign.id
        with factory() as db:
            repo = LocationRepository(db)
            self.assertEqual(
                closest_existing_location_name(repo, "Ворнец", campaign_id),
                "Воронец",
            )
            self.assertIsNone(
                closest_existing_location_name(repo, "Далёкая галактика", campaign_id)
            )
            created = create_exit_stubs(
                repo, elder.connections,
                parent_name=elder.name, campaign_id=campaign_id,
            )
            repo.upsert(elder, campaign_id)
            db.commit()
            self.assertEqual(created, 0)
            self.assertEqual(elder.connections, ["Воронец"])
            self.assertIsNone(repo.get_by_name("Ворнец", campaign_id))
            voronets = repo.get_by_name("Воронец", campaign_id)
            self.assertIn("Староста", voronets.connections)

    def test_repair_rewrites_stored_misspelled_connections(self):
        from bot.world_navigation import repair_misspelled_connections

        factory, campaign, _elder = self._repo()
        campaign_id = campaign.id
        with factory() as db:
            from db.repositories.location_repo import LocationRepository

            loc_repo = LocationRepository(db)
            changes = repair_misspelled_connections(loc_repo, campaign_id)
            db.commit()
            self.assertEqual(changes, [("Староста", "Ворнец", "Воронец")])
            elder = loc_repo.get_by_name("Староста", campaign_id)
            self.assertEqual(elder.connections, ["Воронец"])
            issues = loc_repo.validate_campaign_graph(campaign_id)
            self.assertFalse(any("Ворнец" in issue for issue in issues))

    def test_change_location_canonicalises_misspelled_destination(self):
        import asyncio

        from bot.world_navigation import change_location
        from db.repositories.location_repo import LocationRepository

        factory, campaign, elder = self._repo()
        session = SimpleNamespace(
            campaign=campaign,
            current_location=elder,
            npcs={},
            ollama_client=None,
        )
        dest = asyncio.run(change_location(
            session, "Ворнец", db_factory=factory,
        ))
        self.assertEqual(dest.name, "Воронец")


if __name__ == "__main__":
    unittest.main()
