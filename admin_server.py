"""Local web administration for D&D VK Bot + RealmAI.

Run with: python admin_server.py
The server binds to localhost only; it is not an internet-facing admin API.
"""
from __future__ import annotations

import argparse
import json
import logging
import mimetypes
import os
import re
import sqlite3
import uuid
import zipfile
from datetime import datetime
from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse
import xml.etree.ElementTree as ET

import httpx
from PIL import Image, ImageOps, UnidentifiedImageError

from ai.client import AIClient, LLMParseError, get_ai_metrics
from engine.combat import CombatState
from engine.dice import roll as _roll_dice_expression
from ai.provider_config import (
    PROVIDER_DEFAULTS,
    get_provider_api_key,
    has_provider_api_key,
    load_provider_settings,
    save_provider_settings,
)
from app import characters
from app.adventure_generator import (
    generate_adventure_with_llm,
    generate_adventure as _generate_adventure_offline,
)
from app.illustrations import ILLUSTRATIONS_DIR, generate_illustration
from app.statblock_editor import (
    apply_stat_block_edits,
    stat_block_to_form,
    validate_stat_block,
)
from db.database import get_engine, get_session_factory, init_db
from db.models import CampaignRow, LocationRow, NPCRow, SummaryRow
from engine.character.enums import CharacterClass, Race
from engine.character.models import AbilityScores
from engine.npc_stat_block import NPCStatBlock
from world.campaign import Campaign
from world.location import Location
from world.npc import NPC, NPCDisposition

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
ADVENTURES_DIR = DATA_DIR / "adventures"
PORTRAITS_DIR = DATA_DIR / "character_portraits"
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_PORTRAIT_UPLOAD_BYTES = 8 * 1024 * 1024
MAX_PORTRAIT_PIXELS = 40_000_000
MAX_ADVENTURE_TEXT_CHARS = 120_000
DEFAULT_PORT = 8765
logger = logging.getLogger("dnd_admin")


HTML_PAGE = r"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>D&D · Панель управления</title>
<style>
:root{color-scheme:dark;--bg:#101318;--panel:#191e26;--panel2:#202733;--line:#303a49;--text:#edf1f7;--muted:#a1adbd;--accent:#d9a85d;--green:#73c69a;--red:#e58d8d}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif}
header{padding:24px max(20px,calc((100vw - 1180px)/2));border-bottom:1px solid var(--line);background:#151a22}
header h1{margin:0;font-size:23px}header p{margin:4px 0 0;color:var(--muted)}
main{max-width:1180px;margin:24px auto;padding:0 18px 60px}
nav{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:20px}
nav button,.btn{border:1px solid var(--line);border-radius:9px;background:var(--panel2);color:var(--text);padding:10px 14px;cursor:pointer;font:inherit}
nav button.active,.btn.primary{background:#55412a;border-color:#87683c;color:#fff}
.btn:disabled{opacity:.5;cursor:wait}.panel{display:none;background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:20px;margin-bottom:18px}.panel.active{display:block}
h2{font-size:19px;margin:0 0 12px}h3{font-size:16px;margin:0 0 10px}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:15px}.field{display:flex;flex-direction:column;gap:5px;margin-bottom:12px}
label{color:var(--muted);font-size:13px}input,select,textarea{width:100%;border:1px solid var(--line);border-radius:8px;background:#111720;color:var(--text);padding:10px;font:inherit}
textarea{min-height:110px;resize:vertical}.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}.muted{color:var(--muted)}.small{font-size:12px}
.notice{padding:11px 13px;border:1px solid var(--line);border-radius:9px;color:var(--muted);margin:10px 0}.notice.ok{border-color:#38684f;color:#a8e0bd}.notice.error{border-color:#7b4242;color:#efaaaa}
.list{display:flex;flex-direction:column;gap:7px}.list button{text-align:left;background:#121821;border:1px solid var(--line);border-radius:8px;color:var(--text);padding:11px;cursor:pointer}
.list button.selected{border-color:var(--accent);background:#29231d}
.two{display:grid;grid-template-columns:minmax(220px, .75fr) minmax(0,1.7fr);gap:18px}
.abilities{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:9px}
.stat{background:#121821;border:1px solid var(--line);border-radius:8px;padding:10px}
.stat b{display:block;font-size:12px;color:var(--muted);margin-bottom:5px}
hr{border:0;border-top:1px solid var(--line);margin:18px 0}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#10161e;border:1px solid var(--line);padding:12px;border-radius:8px;max-height:300px;overflow:auto}
.pill{display:inline-block;border:1px solid var(--line);border-radius:99px;padding:2px 8px;color:var(--muted);font-size:12px}
@media(max-width:760px){.grid,.two{grid-template-columns:1fr}.abilities{grid-template-columns:repeat(2,minmax(0,1fr))}header{padding:18px}main{padding:0 12px 40px}.panel{padding:15px}}


/* Character builder (Dice20-style wizard) */
.builder-shell{display:grid;grid-template-columns:210px minmax(0,1fr) 250px;gap:14px;background:#1d2126;border:1px solid #343a42;border-radius:16px;padding:14px;margin-top:12px}
.builder-nav{display:flex;flex-direction:column;gap:6px}
.builder-nav-item{display:flex;align-items:center;gap:10px;text-align:left;background:#26292e;border:1px solid #363c44;border-radius:10px;color:#c7d0da;padding:10px 12px;cursor:pointer;font:inherit;font-size:13px}
.builder-nav-item .bnum{width:24px;height:24px;flex:0 0 24px;border-radius:50%;background:#333a42;color:#aeb9c4;display:grid;place-items:center;font-size:12px;font-weight:700}
.builder-nav-item.active{border-color:#f47d62;color:#fff;background:#2c2723}
.builder-nav-item.active .bnum{background:#f47d62;color:#241d1a}
.builder-nav-item.done .bnum{background:#73c69a;color:#10201a}
.builder-main{min-width:0}
.builder-summary{background:#26292e;border:1px solid #363c44;border-radius:14px;padding:14px;height:fit-content;position:sticky;top:10px}
.builder-avatar{width:64px;height:64px;border-radius:50%;margin:2px auto 8px;display:grid;place-items:center;font-size:26px;font-weight:800;color:#ffe0c8;background:radial-gradient(circle at 35% 25%,#795b48,#342b2b 65%);border:2px solid #9a6d53}
.builder-progress{height:6px;background:#333a42;border-radius:99px;overflow:hidden;margin:8px 0 14px}
.builder-progress-fill{height:100%;background:#f47d62;transition:width .25s}
.pick-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:8px;max-height:300px;overflow:auto;padding:2px}
.pick-card{text-align:left;background:#26292e;border:1px solid #3a4149;border-radius:10px;color:#e8eef4;padding:10px;cursor:pointer;font:inherit}
.pick-card:hover{border-color:#5a6572}
.pick-card.selected{border-color:#f47d62;background:#33261f;box-shadow:inset 0 0 0 1px #f47d62}
.pick-card b{display:block;font-size:14px}
.pick-card .sub{color:#8fa0b0;font-size:11px}
.pick-card .chips{display:flex;gap:4px;flex-wrap:wrap;margin-top:6px}
.pick-card .chip{background:#333a42;border-radius:99px;padding:1px 7px;font-size:10px;color:#b9c6d2}
.ability-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:10px}
.ability-card{background:#26292e;border:1px solid #3a4149;border-radius:12px;padding:10px;text-align:center}
.ability-card .aname{font-size:11px;letter-spacing:.08em;color:#8fa0b0;text-transform:uppercase}
.ability-card input{width:64px;text-align:center;font-size:22px;font-weight:800;background:#1a1e23;border:1px solid #454e59;border-radius:8px;color:#fff;padding:4px}
.ability-card .amod{display:inline-block;margin-top:6px;background:#333a42;border-radius:99px;padding:2px 12px;font-weight:700;color:#f0c9a8}
.ability-card .stepper{display:flex;gap:6px;justify-content:center;margin-top:8px}
.ability-card .stepper button{width:30px;height:28px;border-radius:8px;border:1px solid #454e59;background:#2e343c;color:#e8eef4;cursor:pointer;font-size:15px}
.method-tabs{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:12px}
.method-tab{background:#26292e;border:1px solid #3a4149;color:#c7d0da;border-radius:99px;padding:7px 14px;cursor:pointer;font:inherit;font-size:13px}
.method-tab.active{background:#f47d62;border-color:#f47d62;color:#241d1a;font-weight:700}
.skill-chip{display:inline-flex;align-items:center;gap:6px;background:#26292e;border:1px solid #3a4149;border-radius:99px;padding:7px 12px;cursor:pointer;font-size:13px;color:#dbe4ec}
.skill-chip:has(input:checked){border-color:#f47d62;background:#33261f;color:#ffd9c9}
.skill-chip input{accent-color:#f47d62;width:auto!important}
.builder-step h4{margin:2px 0 10px}
@media(max-width:1000px){.builder-shell{grid-template-columns:1fr}.builder-summary{position:static}.builder-nav{flex-direction:row;flex-wrap:wrap}}

/* Dice20-inspired character sheet: original layout and styling */
.char-browser{display:grid;grid-template-columns:230px minmax(0,1fr);gap:16px;align-items:start}
.char-roster{position:sticky;top:14px;background:#141a20;border:1px solid #2a343e;border-radius:16px;padding:13px}
.btn.danger{background:#713c35;color:#fff;border:1px solid #9a5849}.btn.danger:hover{background:#8c493d}
.char-roster .list{margin-top:12px;max-height:68vh;overflow:auto}
.char-roster .list button{display:flex;flex-direction:column;gap:3px}
.roster-avatar{width:38px;height:38px;flex:0 0 38px;border-radius:50%;overflow:hidden;display:grid;place-items:center;background:#342b2b;border:1px solid #765144;color:#ffe0c8;font-weight:800}.roster-avatar img{width:100%;height:100%;object-fit:cover}.roster-entry{display:flex;align-items:center;gap:10px}.roster-copy{min-width:0;display:flex;flex-direction:column;gap:3px}
.char-roster .list button:before{content:"";display:none}
.char-roster .list button.selected{border-color:#f47d62;background:#2c2422;box-shadow:inset 3px 0 #f47d62}
.char-roster .roster-sub{font-size:11px;color:#91a0ad}
.character-stage{min-width:0}
.sheet-empty{min-height:320px;display:grid;place-items:center;text-align:center;background:#171e24;border:1px dashed #3a4651;border-radius:18px;color:#9eabb7;padding:28px}
.sheet-shell{--sheet-accent:#f47d62;background:#11171c;border:1px solid #2a343e;border-radius:20px;padding:20px;box-shadow:0 12px 35px #0003}
.sheet-head{display:flex;gap:14px;align-items:center;margin-bottom:16px}
.sheet-avatar{width:66px;height:66px;flex:0 0 66px;border-radius:50%;overflow:hidden;display:grid;place-items:center;background:radial-gradient(circle at 35% 25%,#795b48,#342b2b 60%,#171c23);border:2px solid #9a6d53;color:#ffe0c8;font-size:27px;font-weight:800}
.sheet-avatar img{width:100%;height:100%;object-fit:cover}
.portrait-actions{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:8px}.portrait-upload{display:inline-flex;align-items:center;gap:6px;border:1px solid #485564;border-radius:8px;padding:6px 10px;color:#dce5ed;background:#202a33;cursor:pointer;font-size:12px}.portrait-upload input{display:none}.portrait-remove{font-size:12px;padding:6px 10px}
.sheet-identity{min-width:0;flex:1}
.sheet-identity h2{font-size:22px;margin:0 0 2px;letter-spacing:.01em}
.sheet-identity .subline{color:#a7b2bd;font-size:13px}
.sheet-level{display:inline-flex;align-items:center;justify-content:center;min-width:28px;height:28px;padding:0 8px;border-radius:99px;background:#e96f55;color:#fff;font-weight:800;font-size:12px;margin-left:7px}
.sheet-head-meta{display:flex;gap:8px;flex-wrap:wrap;margin-top:7px}
.sheet-chip{display:inline-flex;align-items:center;gap:5px;border:1px solid #34404a;background:#1a2229;color:#b8c2cb;border-radius:99px;padding:4px 9px;font-size:11px}
.sheet-hero{display:grid;grid-template-columns:minmax(210px,1.4fr) repeat(4,minmax(80px,.55fr));gap:9px;margin-bottom:12px}
.sheet-hp,.sheet-metric{background:#1b232a;border:1px solid #313d47;border-radius:13px;padding:12px;min-width:0}
.sheet-hp-top{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:9px}
.sheet-hp-value{font-size:26px;font-weight:850;line-height:1;color:#ff8b70}
.sheet-hp-value small{font-size:13px;color:#b7c1ca;font-weight:600}
.sheet-hp-state{font-size:11px;color:#85d5a5}
.sheet-hp-track{height:9px;background:#303c43;border-radius:20px;overflow:hidden}
.sheet-hp-fill{height:100%;background:linear-gradient(90deg,#43c58b,#79df9e);border-radius:20px}
.sheet-metric{text-align:center;display:flex;flex-direction:column;justify-content:center}
.sheet-metric span{font-size:10px;text-transform:uppercase;letter-spacing:.08em;color:#9ba8b4}
.sheet-metric strong{font-size:23px;line-height:1.2;color:#f1f3f5}
.sheet-meta-line{display:flex;gap:7px;flex-wrap:wrap;margin:0 0 12px}
.sheet-states{display:flex;gap:7px;flex-wrap:wrap;margin-bottom:12px}
.sheet-state{padding:5px 9px;border-radius:9px;background:#382b28;border:1px solid #765144;color:#ffc2ac;font-size:11px}
.sheet-abilities{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:8px;margin:0 0 16px}
.sheet-ability{background:#1b232a;border:1px solid #313d47;border-radius:12px;padding:9px 5px;text-align:center}
.sheet-ability span{display:block;color:#9ba8b4;font-size:10px;text-transform:uppercase;letter-spacing:.06em}
.sheet-ability strong{display:block;font-size:21px;line-height:1.2;color:#f5f6f7}
.sheet-ability em{font-size:11px;color:#f49a7f;font-style:normal}
.sheet-workspace{display:grid;grid-template-columns:158px minmax(0,1fr);gap:12px;min-height:350px}
.sheet-tabs{display:flex;flex-direction:column;gap:5px;background:#171e24;border:1px solid #2b353f;border-radius:14px;padding:8px;align-self:start}
.sheet-tab{border:0!important;background:transparent!important;color:#aab5bf!important;text-align:left!important;border-radius:9px!important;padding:9px 10px!important;font:inherit;cursor:pointer;display:flex;align-items:center;gap:8px}
.sheet-tab.active{background:#e9785e!important;color:#fff!important;font-weight:700;box-shadow:0 4px 14px #0003}
.sheet-tab .tab-icon{width:18px;text-align:center;opacity:.9}
.sheet-content{min-width:0;background:#171e24;border:1px solid #2b353f;border-radius:14px;padding:16px}
.sheet-content h3{margin:0 0 12px;font-size:16px}
.sheet-section-head{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:12px}
.sheet-section-head h3{margin:0}
.sheet-count{font-size:11px;color:#9eabb6}
.sheet-card-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:9px}
.sheet-card{background:#1e272f;border:1px solid #34404a;border-radius:12px;padding:12px;min-width:0}
.sheet-card h4{margin:0 0 6px;font-size:13px;color:#e5e9ec}
.sheet-card p{margin:4px 0;color:#aeb9c3;font-size:12px;white-space:pre-wrap;overflow-wrap:anywhere}
.sheet-card .sheet-card-value{font-size:18px;font-weight:800;color:#f4a086}
.sheet-list{display:flex;flex-direction:column;gap:7px}
.sheet-row{display:flex;align-items:center;justify-content:space-between;gap:12px;background:#1e272f;border:1px solid #34404a;border-radius:10px;padding:9px 12px}
.sheet-row span{min-width:0;overflow-wrap:anywhere;font-size:13px}
.sheet-row strong{font-size:14px;color:#f4a086;white-space:nowrap}
.sheet-tag-list{display:flex;gap:7px;flex-wrap:wrap}
.sheet-tag{border-radius:8px;border:1px solid #3c4852;background:#222d36;padding:6px 9px;color:#d9e0e5;font-size:12px}
.sheet-empty-list{border:1px dashed #394651;border-radius:12px;padding:20px;color:#8f9da9;text-align:center;font-size:13px}
.sheet-filter{max-width:320px;margin-bottom:11px}
.sheet-edit-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
.sheet-edit-grid .field{margin:0}
.sheet-edit-grid label{font-size:11px}
.sheet-save-row{display:flex;justify-content:flex-end;margin-top:14px}
.sheet-content .abilities{margin:8px 0 14px}
.sheet-content .stat{background:#202a33}
.sheet-content .stat input{padding:7px}
@media(max-width:980px){.sheet-hero{grid-template-columns:repeat(4,minmax(0,1fr))}.sheet-hp{grid-column:span 4}.char-browser{grid-template-columns:190px minmax(0,1fr)}}
@media(max-width:720px){.char-browser{grid-template-columns:1fr}.char-roster{position:static}.char-roster .list{max-height:180px}.sheet-shell{padding:12px}.sheet-head{gap:10px}.sheet-avatar{width:54px;height:54px;flex-basis:54px}.sheet-identity h2{font-size:19px}.sheet-hero{grid-template-columns:repeat(2,minmax(0,1fr))}.sheet-hp{grid-column:span 2}.sheet-abilities{grid-template-columns:repeat(3,minmax(0,1fr))}.sheet-workspace{grid-template-columns:1fr}.sheet-tabs{flex-direction:row;overflow-x:auto;position:sticky;top:0;z-index:2}.sheet-tab{flex:0 0 auto;white-space:nowrap}.sheet-content{padding:12px}.sheet-card-grid{grid-template-columns:1fr}.sheet-edit-grid{grid-template-columns:1fr}}
</style>
</head>
<body>
<header><h1>⚔️ D&D · Панель управления</h1><p>Настройка ИИ-мастера, кампаний, персонажей и приключений</p></header>
<main>
<nav>
<button class="active" data-tab="ai">Модель ИИ</button>
<button data-tab="campaigns">Кампании и NPC</button>
<button data-tab="characters">Персонажи игроков</button>
<button data-tab="create2024">Создание персонажа 2024</button>
<button data-tab="create5e">Создание персонажа 5e</button>
<button data-tab="adventures">Импорт приключения</button>
<button data-tab="map">Карта мира</button>
<button data-tab="player">Кабинет игрока</button>
<button data-tab="gm">Бой и кости</button>
</nav>

<section id="tab-ai" class="panel active">
<h2>Провайдер и модель</h2>
<p class="muted">Выбранная модель применяется ко всем игровым ролям RealmAI при следующем запросе. Перезапуск VK-бота не требуется. Модель выбирается из списка провайдера (список загружается автоматически); если нужной модели нет в каталоге — выбери «Свой ID модели…» и укажи ID вручную.</p>
<div class="grid">
<div class="field"><label for="provider">Провайдер</label><select id="provider"><option value="ollama">Ollama — локально</option><option value="vega">ВЕГА API</option><option value="opencode">OpenCode (Zen)</option><option value="openai_compatible">Другой OpenAI-совместимый API</option></select></div>
<div class="field"><label for="model">Модель</label><select id="model"><option value="">Загружаю список моделей…</option></select><input id="model-filter" type="search" placeholder="Фильтр моделей: например, qwen или ernie" autocomplete="off"><label class="small" style="display:flex;gap:7px;align-items:center"><input type="checkbox" id="model-free-only" style="width:auto"> Только бесплатные</label><input id="model-custom" style="display:none" placeholder="ID модели вручную" autocomplete="off"><div id="model-hint" class="muted small"></div></div>
<div class="field"><label for="free-model">Бесплатные модели (OpenCode)</label><select id="free-model"><option value="">Загружаю список…</option></select><div class="row"><button class="btn" id="apply-free-model" type="button">Выбрать и применить</button><span id="free-model-hint" class="muted small"></span></div><div class="muted small">Список бесплатных чат-моделей из OpenCode и каталога провайдера. Выбор сразу сохраняет провайдера, адрес и модель.</div></div>
<div class="field"><label for="base-url">Адрес API</label><input id="base-url" placeholder="http://localhost:11434"></div>
<div class="field"><label for="api-key">API-ключ</label><input id="api-key" type="password" autocomplete="new-password" placeholder="Оставь пустым, чтобы не менять сохранённый ключ"><div id="key-state" class="muted small"></div></div>
</div>
<div class="row"><button class="btn" id="load-models">Обновить список моделей</button><button class="btn primary" id="save-ai">Сохранить настройки</button><button class="btn" id="test-ai">Проверить модель</button></div>
<div id="ai-status" class="notice">Настройки загружаются…</div>
<div id="provider-health" class="muted small"></div>
<div class="notice small">Ключ API сохраняется только в локальном .env с ограниченными правами доступа. Он не передаётся обратно в браузер и не попадает в Git.</div>
</section>

<section id="tab-campaigns" class="panel">
<h2>Кампании и неигровые персонажи</h2>
<div class="two">
<div>
 <div class="row"><strong>Кампании</strong><button class="btn" id="reload-campaigns">Обновить</button></div>
 <div class="field" style="margin-top:10px"><label for="new-campaign-name">Новая кампания</label><input id="new-campaign-name" maxlength="100" placeholder="Название приключения"></div>
 <button class="btn primary" id="create-campaign" style="width:100%;margin-bottom:12px">Создать кампанию</button>
 <div id="campaign-list" class="list"></div>
</div>
<div><div id="campaign-detail" class="muted">Выбери кампанию слева.</div><hr><div class="two">
<div><h3>NPC / противники</h3><div id="npc-list" class="list"></div></div>
<div><div id="npc-editor" class="muted">Выбери NPC для редактирования.</div></div>
</div></div>
</div>
<div id="campaign-status" class="notice">Данные загружаются из RealmAI.</div>
<hr><h3>Бестиарий</h3><div class="row"><input id="bestiary-search" placeholder="Поиск: goblin, orc, dragon"><button class="btn" id="load-bestiary">Показать</button></div><div id="bestiary-list" class="muted">Нажми «Показать», чтобы загрузить монстров и NPC-архетипы.</div>
</section>

<section id="tab-characters" class="panel">
<h2>Листы персонажей</h2>
<p class="muted">Интерактивный просмотр импортированных карточек VK. Разделы показывают только те данные, которые найдены в листе персонажа.</p>
<div class="char-browser">
  <aside class="char-roster">
    <div class="row" style="justify-content:space-between"><strong>Герои</strong><button class="btn" id="reload-characters">↻</button></div>
    <div id="character-list" class="list"></div>
    <div style="margin-top:14px"><strong>Архив</strong><div id="archived-list" class="list" style="margin-top:6px"></div></div>
    <div class="field" style="margin-top:14px"><label for="dice20-file">Импорт из Dice20 (JSON)</label><input id="dice20-file" type="file" accept=".json,application/json"></div>
    <button class="btn primary" id="import-dice20" style="width:100%">Загрузить в выбранного героя</button>
    <div class="small muted" style="margin-top:7px">Обновит данные выбранного персонажа, сохранив его VK ID и запись PDF.</div>
  </aside>
  <div id="character-editor" class="character-stage"><div class="sheet-empty"><div><div style="font-size:34px;margin-bottom:8px">⚔️</div><strong>Выбери героя</strong><div class="small" style="margin-top:5px">Здесь появится его интерактивный лист</div></div></div></div>
</div>
<div id="character-status" class="notice">Данные загружаются.</div>
<div id="feature-modal" style="display:none;position:fixed;inset:0;background:rgba(0,0,0,.55);z-index:60;align-items:center;justify-content:center"><div class="sheet-card" style="max-width:540px;width:92%;max-height:82vh;overflow:auto"><div class="sheet-section-head"><h4 id="feature-modal-title"></h4><button class="btn" id="feature-modal-close" type="button">✕</button></div><p class="muted small" id="feature-modal-meta"></p><p id="feature-modal-desc"></p></div></div>
</section>

<section id="tab-create2024" class="panel">
<h2>Создание персонажа 2024</h2>
<p class="muted">Конструктор в стиле Dice20: шаги раса → класс → предыстория → характеристики → навыки → снаряжение и заклинания → проверка. Каталоги — полные движковые dnd.su (117 рас и 31 класс, включая сеттинги и хоумбрю), гибкие расовые бонусы 2024 (+2/+1 или +1×3) либо табличные 2014. Уровень 1.</p>
<div class="row"><button class="btn primary" id="open-builder">🧙 Создать персонажа 2024</button><span class="muted small" id="builder-step-label"></span></div>
<div id="builder-root"></div>
<div id="create2024-status" class="notice">Мастер откроется по кнопке выше. Каталоги загружаются с сервера.</div>
</section>

<section id="tab-create5e" class="panel">
<h2>Создание персонажа по правилам 5e</h2>
<p class="muted">Редакция 5e с выбором источников: Книга игрока (фиксированные бонусы рас) плюс расширенные каталоги — Tasha, Mordenkainen Presents: Monsters of the Multiverse, Eberron, Ravnica, Spelljammer, Theros, Critical Role и прочее с dnd.su (для этих рас — гибкие бонусы +2/+1 в стиле MPMM). 13 фонов PHB с инструментами, оружие по таблице PHB. Характеристики — покупка очков, стандартный массив или броски 4к6. Уровень 1.</p>
<div class="row"><button class="btn primary" id="open-builder5e">🧙 Создать персонажа по 5e</button></div>
<div id="builder5e-root"></div>
<div id="create5e-status" class="notice">Мастер откроется по кнопке выше. Каталоги загружаются с сервера.</div>
</section>

<section id="tab-adventures" class="panel">
<h2>Загрузка готового приключения</h2>
<p class="muted">Загрузи PDF, DOCX, TXT или Markdown. ИИ подготовит черновик кампании, локаций и NPC. Перед импортом проверь результат: недостающие характеристики будут отмечены для ручной проверки.</p>
<div class="field"><label for="adventure-file">Файл приключения</label><input id="adventure-file" type="file" accept=".pdf,.docx,.txt,.md"></div>
<div class="row"><button class="btn primary" id="upload-adventure">Загрузить файл</button><button class="btn" id="reload-adventures">Список загруженных</button></div>
<hr>
<h3>Сгенерировать приключение «под ключ»</h3>
<div class="grid"><div class="field"><label>Тема</label><input id="gen-theme" placeholder="Например: северное фэнтези, пропал староста"></div><div class="row"><div class="field"><label>Уровень партии</label><input id="gen-level" type="number" min="1" max="20" value="1"></div><div class="field"><label>Игроков</label><input id="gen-size" type="number" min="1" max="8" value="3"></div><label class="row"><input id="gen-llm" type="checkbox" style="width:auto"> Через модель</label></div></div>
<div class="row"><button class="btn primary" id="generate-adventure">Сгенерировать приключение</button><span class="muted small">Создаст готовый черновик: локации, NPC и боевой блок врага — дальше проверь и импортируй как обычно.</span></div>
<div id="adventure-list" class="list" style="margin-top:12px"></div>
<div id="adventure-preview" style="margin-top:16px"></div>
<div id="adventure-status" class="notice">Поддерживаются текстовые PDF, DOCX, TXT и MD. Сканированные PDF без текстового слоя пока требуют OCR-обработки отдельно.</div>
</section>
<section id="tab-map" class="panel">
<h2>Карта мира</h2>
<div class="row"><select id="map-campaign" style="max-width:320px"></select><button class="btn" id="load-map">Показать карту</button></div>
<div id="world-map" style="margin-top:12px"></div>
<div id="map-detail" class="muted">Выбери кампанию и нажми «Показать карту». Клик по узлу — подробности локации.</div>
<div id="map-status" class="notice">Карта строится по связям локаций кампании.</div>
</section>

<section id="tab-player" class="panel">
<h2>Кабинет игрока</h2>
<p class="muted">Лист, активные задания и журнал выбранного персонажа, цифровые броски костей.</p>
<div class="row"><select id="player-character" style="max-width:320px"></select><button class="btn" id="load-player">Открыть кабинет</button></div>
<div id="player-summary" style="margin-top:12px"></div>
<div id="player-quests"></div>
<div id="player-journal"></div>
<hr><h3>Цифровые броски</h3>
<div class="row"><button class="btn" onclick="rollCabinetDice('1d20','player-dice-result')">d20</button><button class="btn" onclick="rollCabinetDice('1d100','player-dice-result')">d100</button><button class="btn" onclick="rollCabinetDice('2d6','player-dice-result')">2d6</button><button class="btn" onclick="rollCabinetDice('1d8+3','player-dice-result')">1d8+3</button></div>
<div id="player-dice-result" class="notice" style="margin-top:10px">Бросок ещё не сделан.</div>
<div id="player-status" class="notice">Выбери персонажа.</div>
</section>

<section id="tab-gm" class="panel">
<h2>Бой и кости (GM)</h2>
<p class="muted">Просмотр сохранённого боя кампании (только чтение) и произвольные броски костей.</p>
<div class="row"><select id="gm-campaign" style="max-width:320px"></select><button class="btn" id="load-gm-combat">Показать бой</button></div>
<div id="gm-combat" style="margin-top:12px"></div>
<pre id="gm-grid"></pre>
<hr><h3>Бросок костей</h3>
<div class="row"><input id="gm-dice-expr" value="2d6" style="max-width:200px" placeholder="2d6+3"><button class="btn" id="gm-roll-dice">Бросить</button></div>
<div id="gm-dice-result" class="notice" style="margin-top:10px">Выражение в формате NdS±M.</div>
<div id="gm-status" class="notice">Выбери кампанию.</div>
</section>
</main>
<script>
const $ = id => document.getElementById(id);
let selectedCampaign = null, selectedNpc = null, selectedCharacter = null, selectedAdventure = null, currentDraft = null;
let selectedCharacterData = null, selectedCharacterTab = 'combat', skillFilter = '';
const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
async function api(url, options={}) {
  const response = await fetch(url, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || ('HTTP '+response.status));
  return data;
}
function status(id, text, kind='') { $(id).textContent=text; $(id).className='notice '+kind; }
document.querySelectorAll('nav button').forEach(button => button.addEventListener('click', () => {
  document.querySelectorAll('nav button').forEach(b=>b.classList.toggle('active',b===button));
  document.querySelectorAll('.panel').forEach(p=>p.classList.toggle('active',p.id==='tab-'+button.dataset.tab));
}));
function defaultBase(provider){return provider==='vega'?'https://api.vega.chat/api/v1':provider==='opencode'?'https://opencode.ai/inference/openai/v1':provider==='ollama'?'http://localhost:11434':'';}
let availableModels=[]; let modelsLoaded=false; let modelLoadSeq=0;
const CUSTOM_MODEL='__custom__';
function preferredModel(provider){return provider==='ollama'?'qwen3.5:4b':provider==='vega'?'baidu/ernie-5.5-flash-preview:free':provider==='opencode'?'deepseek-v4.1-flash-free':'';}
function currentModel(){
  return $('model').value===CUSTOM_MODEL ? $('model-custom').value.trim() : ($('model').value||'');
}
function setCustomModelVisible(visible){ $('model-custom').style.display=visible?'':'none'; if(visible)$('model-custom').focus(); }
function renderModelOptions(wanted){
  const sel=$('model');
  if(!modelsLoaded){
    sel.innerHTML=''; const o=document.createElement('option'); o.value=wanted||''; o.textContent=wanted||'Загружаю список моделей…'; sel.appendChild(o);
    setCustomModelVisible(false); $('model-hint').textContent=''; return;
  }
  const filter=($('model-filter').value||'').trim().toLowerCase();
  const freeOnly=$('model-free-only').checked;
  const filtered=availableModels.filter(m=>(!freeOnly||m.free)&&(!filter||m.id.toLowerCase().includes(filter)||(m.label||'').toLowerCase().includes(filter)));
  sel.innerHTML='';
  if(wanted && wanted!==CUSTOM_MODEL && availableModels.length && !availableModels.some(m=>m.id===wanted)){
    const o=document.createElement('option'); o.value=wanted; o.textContent=wanted+' (текущая)'; sel.appendChild(o);
  }
  filtered.forEach(m=>{const o=document.createElement('option'); o.value=m.id; o.textContent=(m.free?'🆓 ':'')+((m.label&&m.label!==m.id)?m.label+' — '+m.id:m.id); sel.appendChild(o);});
  const custom=document.createElement('option'); custom.value=CUSTOM_MODEL; custom.textContent='Свой ID модели…'; sel.appendChild(custom);
  const values=[...sel.options].map(o=>o.value);
  if(wanted && values.includes(wanted)) sel.value=wanted;
  else if(wanted===CUSTOM_MODEL || !availableModels.length) sel.value=CUSTOM_MODEL;
  else if(filtered.length) sel.value=filtered[0].id;
  setCustomModelVisible(sel.value===CUSTOM_MODEL);
  const freeCount=availableModels.filter(m=>m.free).length;
  $('model-hint').textContent=availableModels.length?('Моделей: '+availableModels.length+' · бесплатных: '+freeCount+(freeOnly?' · фильтр включён':'')+(filter?' · показано: '+filtered.length+' · сохранённая модель может быть скрыта фильтром':'')):'Список пуст — укажи ID модели вручную.';
}
async function loadModelList(wanted){
  const seq=++modelLoadSeq;
  const provider=$('provider').value;
  const selected=wanted!==undefined?wanted:currentModel();
  modelsLoaded=false; renderModelOptions(selected);
  $('load-models').disabled=true;
  try{
    const r=await api('/api/models',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({provider:provider,base_url:$('base-url').value,api_key:$('api-key').value})});
    if(seq!==modelLoadSeq)return;
    availableModels=r.models||[]; modelsLoaded=true;
    let chosen=selected;
    if(!chosen) chosen=availableModels.some(m=>m.id===preferredModel(provider))?preferredModel(provider):'';
    renderModelOptions(chosen);
    status('ai-status','Получено моделей: '+availableModels.length+(r.note?' · '+r.note:''),'ok');
  }catch(e){
    if(seq!==modelLoadSeq)return;
    availableModels=[]; modelsLoaded=true;
    if(selected && selected!==CUSTOM_MODEL)$('model-custom').value=selected;
    renderModelOptions(CUSTOM_MODEL);
    status('ai-status',e.message+' Можно указать ID модели вручную.','error');
  }finally{
    if(seq===modelLoadSeq)$('load-models').disabled=false;
  }
}
$('model').addEventListener('change',()=>setCustomModelVisible($('model').value===CUSTOM_MODEL));
$('model-filter').addEventListener('input',()=>renderModelOptions(currentModel()));
$('model-free-only').addEventListener('change',()=>renderModelOptions(currentModel()));
async function loadFreeModels(){
  const sel=$('free-model');
  try{
    const r=await api('/api/free-models',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({provider:$('provider').value,base_url:$('base-url').value,api_key:$('api-key').value})});
    const models=r.models||[];
    sel.innerHTML='';
    if(!models.length){const o=document.createElement('option');o.value='';o.textContent='Бесплатные модели не найдены';sel.appendChild(o);}
    const currentProvider=$('provider').value;
    models.forEach(m=>{const o=document.createElement('option');o.value=m.id;o.textContent=(m.provider&&m.provider!==currentProvider?'['+m.provider+'] ':'')+((m.label&&m.label!==m.id)?m.label+' — '+m.id:m.id);o.dataset.provider=m.provider||'';o.dataset.base=m.base_url||'';sel.appendChild(o);});
    const src=r.source==='opencode'?'OpenCode':r.source==='opencode+catalog'?'OpenCode + каталог':'каталог провайдера';
    $('free-model-hint').textContent=models.length?(models.length+' шт. · источник: '+src):(r.note||'Список пуст');
    const saved=currentModel();
    if(saved && models.some(m=>m.id===saved)) sel.value=saved;
  }catch(e){
    sel.innerHTML='';const o=document.createElement('option');o.value='';o.textContent='Не удалось загрузить список';sel.appendChild(o);
    $('free-model-hint').textContent=e.message;
  }
}
$('apply-free-model').onclick=async()=>{
  const sel=$('free-model'); const opt=sel.options[sel.selectedIndex];
  if(!opt||!opt.value){status('ai-status','Сначала выбери бесплатную модель.','error');return;}
  const provider=opt.dataset.provider||$('provider').value;
  $('provider').value=provider;
  $('base-url').value=opt.dataset.base||defaultBase(provider);
  $('model-filter').value='';
  status('ai-status','Применяю бесплатную модель '+opt.value+'…');
  await loadModelList(opt.value);
  $('save-ai').click();
};
$('provider').addEventListener('change',async () => {
  const p=$('provider').value; $('base-url').value=defaultBase(p);
  availableModels=[]; modelsLoaded=false; $('model-filter').value=''; $('model-custom').value='';
  await loadModelList(preferredModel(p));
  await loadFreeModels();
});
async function loadConfig(){
  try{
    const c=await api('/api/config'); $('provider').value=c.provider; $('base-url').value=c.base_url; $('model-custom').value=c.model||'';
    $('key-state').textContent=c.has_api_key?'Ключ уже сохранён на сервере.':'Для этого провайдера ключ пока не сохранён.';
    status('ai-status','Текущая конфигурация: '+c.provider+' · '+c.model,'ok');
    await loadModelList(c.model);
    await loadFreeModels();
    try{const h=await api('/api/health');$('provider-health').textContent='Здоровье провайдера: '+(h.reachable?'доступно':'недоступно')+' ('+h.detail+') · campaign.db: '+(h.campaign_db?'есть':'нет')+' · realmai.db: '+(h.realmai_db?'есть':'нет');}catch(e){}
  }catch(e){status('ai-status',e.message,'error');}
}
$('load-models').onclick=()=>loadModelList(currentModel());
$('save-ai').onclick=async()=>{
  const model=currentModel();
  if(!model){status('ai-status','Выбери модель из списка или укажи ID вручную.','error');return;}
  status('ai-status','Сохраняю настройки…');
  try{const r=await api('/api/config',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({provider:$('provider').value,model:model,base_url:$('base-url').value,api_key:$('api-key').value})});$('api-key').value='';$('key-state').textContent=r.has_api_key?'Ключ сохранён.':'Ключ не задан.';status('ai-status','Настройки сохранены: '+r.provider+' · '+r.model+'. Новые запросы бота используют выбранного провайдера.','ok');}
  catch(e){status('ai-status',e.message,'error');}
};
$('test-ai').onclick=async()=>{
  status('ai-status','Отправляю короткий тестовый запрос…');
  try{const r=await api('/api/test',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});status('ai-status','Ответ модели ('+r.model+'):\n'+r.answer,'ok');}
  catch(e){status('ai-status',e.message,'error');}
};
function statInputs(prefix, stats){const names=[['STR','СИЛ'],['DEX','ЛОВ'],['CON','ТЕЛ'],['INT','ИНТ'],['WIS','МДР'],['CHA','ХАР']];return '<div class="abilities">'+names.map(([key,label])=>'<div class="stat"><b>'+label+'</b><input type="number" min="1" max="30" id="'+prefix+'-'+key+'" value="'+escapeHtml(stats?.[key]??10)+'"></div>').join('')+'</div>';}
async function loadCampaigns(){
  try{
    const r=await api('/api/campaigns');
    $('campaign-list').innerHTML='';
    r.campaigns.forEach(c=>{
      const b=document.createElement('button');
      b.className=c.id===selectedCampaign?'selected':'';
      b.textContent=c.name+' · '+c.npc_count+' NPC · '+c.location_count+' локаций'+(c.vk_peer_id?' · VK '+c.vk_peer_id:'')+(c.status==='archived'?' · архив':'');
      b.onclick=()=>openCampaign(c.id);
      $('campaign-list').appendChild(b);
    });
    status('campaign-status','Кампаний: '+r.campaigns.length,'ok');
  }catch(e){status('campaign-status',e.message,'error');}
}
$('create-campaign').onclick=async()=>{
  const name=$('new-campaign-name').value.trim();
  if(!name){status('campaign-status','Укажи название новой кампании.','error');return;}
  try{
    const c=await api('/api/campaigns',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name})});
    $('new-campaign-name').value='';
    status('campaign-status','Кампания создана.','ok');
    await openCampaign(c.id);
  }catch(e){status('campaign-status',e.message,'error');}
};
async function openCampaign(id){
  selectedCampaign=id;selectedNpc=null;await loadCampaigns();
  try{
    const c=await api('/api/campaigns/'+encodeURIComponent(id));
    const archived=c.status==='archived';
    const assigned=c.characters||[];
    const available=c.available_characters||[];
    const characterOptions=available.map(ch=>'<option value="'+ch.id+'">'+escapeHtml(ch.name)+' · VK '+ch.vk_user_id+'</option>').join('');
    const assignedHtml=assigned.length?assigned.map(ch=>
      '<div class="notice"><b>'+escapeHtml(ch.name)+'</b><div class="small muted">VK '+ch.vk_user_id+' · персонаж #'+ch.character_id+' · HP '+ch.hp+'/'+ch.max_hp+' · КД '+(ch.ac??'—')+' · ур. '+(ch.level??'—')+' · опыт '+(ch.experience??'—')+' · золото '+(ch.gold??'—')+(ch.reputation?' · репутация '+ch.reputation.score+' ('+escapeHtml(ch.reputation.label)+')':'')+(ch.levelup_pending_count?' · ⬆ выбор улучшения: '+ch.levelup_pending_count:'')+'</div><button class="btn danger" data-unassign="'+ch.character_id+'">Убрать из кампании</button></div>'
    ).join(''):'<div class="notice">Персонажи ещё не назначены. Назначение не меняет исходную карточку.</div>';
    const locationsHtml=c.locations.map((l,i)=>
      '<div class="notice"><div class="field"><label>Название</label><input id="location-name-'+i+'" value="'+escapeHtml(l.name)+'"></div><div class="field"><label>Описание</label><textarea id="location-description-'+i+'">'+escapeHtml(l.description)+'</textarea></div><div class="field"><label>Переходы (JSON-массив имён)</label><input id="location-connections-'+i+'" value="'+escapeHtml(JSON.stringify(l.connections||[]))+'"></div><button class="btn" data-save-location="'+i+'">Сохранить локацию</button></div>'
    ).join('');
    const summariesHtml='<hr><h3>Итоги сессий (recap)</h3>'+((c.summaries&&c.summaries.length)?c.summaries.map(s=>'<div class="notice"><div class="small muted">'+escapeHtml(s.start_interaction)+'–'+escapeHtml(s.end_interaction)+'</div>'+escapeHtml(s.text)+'</div>').join(''):'<div class="muted small">Сводок пока нет.</div>');
    const factsHtml='<hr><h3>Факты и журнал</h3>'+((c.facts&&c.facts.length)?c.facts.map(f=>'<div class="notice"><b>'+escapeHtml(f.category)+'</b> <span class="muted small">['+escapeHtml(f.id)+']</span><div>'+escapeHtml(f.fact)+'</div></div>').join(''):'<div class="muted small">Подтверждённых фактов пока нет.</div>');
    const recapsHtml=((c.recaps&&c.recaps.length)?c.recaps.map(r=>'<div class="notice"><div class="small muted">'+escapeHtml(r.created_at||'')+'</div><pre>'+escapeHtml(r.text)+'</pre></div>').join(''):'<div class="muted small">Итогов сессии пока нет — нажми «Собрать итоги».</div>');
    const factionsHtml='<hr><h3>Часы фракций</h3>'+((c.factions&&c.factions.length)?c.factions.map(f=>'<div class="notice"><b>'+escapeHtml(f.name)+'</b> <span class="muted small">'+f.filled+'/'+f.total+(f.status==='completed'?' · завершено':'')+(f.note?' · '+escapeHtml(f.note):'')+'</span><div class="builder-progress" style="margin:6px 0"><div class="builder-progress-fill" style="width:'+Math.round(f.filled/Math.max(1,f.total)*100)+'%"></div></div><div class="row"><button class="btn" data-faction-delta="-1" data-fid="'+f.id+'">−1 сегмент</button><button class="btn" data-faction-delta="1" data-fid="'+f.id+'">+1 сегмент</button><button class="btn danger" data-faction-del="'+f.id+'">Удалить</button></div></div>').join(''):'<div class="muted small">Часов пока нет. Добавь угрозу или фракцию — при заполнении часов в журнал запишется слух.</div>')+'<div class="row"><input id="faction-name" placeholder="Название фракции / угрозы" style="max-width:250px"><input id="faction-total" type="number" min="1" max="12" value="6" style="width:80px"><input id="faction-note" placeholder="Заметка (необязательно)" style="max-width:220px"><button class="btn" id="faction-add">Добавить часы</button></div>';
    const stage6Html='<hr><h3>Итоги, снимки и пакет кампании</h3><div class="row"><button class="btn primary" id="build-recap">📜 Собрать итоги с прошлого раза</button><button class="btn" id="export-package">📦 Скачать пакет кампании (JSON)</button><span class="muted small">Снимков для отката: '+escapeHtml(c.snapshots_count??0)+' (откат — в VK: /мастер откат)</span></div><div id="recap-out">'+recapsHtml+'</div><div class="field" style="margin-top:12px"><label>Импорт пакета кампании (JSON из экспорта)</label><textarea id="import-package-text" style="min-height:90px" placeholder="Вставь JSON пакета…"></textarea></div><div class="row"><input id="import-package-name" placeholder="Название (необязательно)" style="max-width:260px"><input id="import-package-peer" type="number" placeholder="VK peer_id (необязательно)" style="max-width:200px"><button class="btn" id="import-package">Импортировать как новую кампанию</button></div>';
    $('campaign-detail').innerHTML=
      '<h3>'+escapeHtml(c.name)+'</h3>'+
      '<div class="muted small">ID: '+escapeHtml(c.id)+' · статус: '+(archived?'архив':'активна')+'</div>'+
      '<div class="field"><label>Название кампании</label><input id="campaign-rename" maxlength="100" value="'+escapeHtml(c.name)+'"></div>'+
      '<div class="row"><button class="btn" id="rename-campaign" '+(archived?'disabled':'')+'>Переименовать</button><button class="btn danger" id="archive-campaign" '+(archived?'disabled':'')+'>В архив</button></div>'+
      '<p>'+escapeHtml(c.current_location||'Стартовая локация не выбрана')+'</p>'+
      '<p>'+c.locations.length+' локаций · '+c.npcs.length+' NPC · '+assigned.length+' персонажей игроков</p>'+
      (archived?'<div class="notice">Кампания архивирована. Она сохранена, но больше не может быть активирована в VK.</div>':
        '<p class="muted small">'+(c.vk_peer_id?'Сейчас активна в VK peer_id '+c.vk_peer_id:'Не привязана к VK-беседе')+'</p>'+
        '<div class="field"><label>VK peer_id — активировать кампанию в беседе</label><input type="number" id="bind-peer" value="'+(c.vk_peer_id||'')+'" placeholder="ID беседы VK"></div><button class="btn primary" id="bind-campaign">Активировать кампанию в беседе</button>')+
      '<hr><h3>Персонажи игроков</h3>'+
      (archived?'':('<div class="field"><label>Назначить персонажа</label><select id="campaign-character-select"><option value="">Выбери персонажа</option>'+characterOptions+'</select></div><button class="btn" id="assign-character">Добавить персонажа в кампанию</button>'))+
      assignedHtml+
      '<hr><h3>Локации</h3>'+
      (archived?'':('<div class="field"><label>Новая локация</label><input id="new-location-name" maxlength="100" placeholder="Название"></div><div class="field"><label>Описание</label><textarea id="new-location-description"></textarea></div><button class="btn" id="create-location">Добавить локацию</button>'))+
      locationsHtml+
      summariesHtml+
      factsHtml+
      stage6Html+
      factionsHtml+
      (archived?'':('<hr><h3>Новый NPC</h3><div class="field"><label>Имя NPC</label><input id="new-npc-name" maxlength="100" placeholder="Имя"></div><div class="field"><label>Описание</label><textarea id="new-npc-description"></textarea></div><div class="field"><label>Характер</label><textarea id="new-npc-personality"></textarea></div><button class="btn" id="create-npc">Создать NPC</button>'));
    const rename=$('rename-campaign');
    if(rename)rename.onclick=async()=>{
      try{await api('/api/campaigns/'+encodeURIComponent(id)+'/rename',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:$('campaign-rename').value})});status('campaign-status','Название кампании обновлено.','ok');await openCampaign(id);}
      catch(e){status('campaign-status',e.message,'error');}
    };
    const archive=$('archive-campaign');
    if(archive)archive.onclick=async()=>{
      if(!confirm('Переместить кампанию в архив? Все данные и история сохранятся.'))return;
      try{await api('/api/campaigns/'+encodeURIComponent(id)+'/archive',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});status('campaign-status','Кампания архивирована, данные сохранены.','ok');await openCampaign(id);}
      catch(e){status('campaign-status',e.message,'error');}
    };
    const buildRecap=$('build-recap');
    if(buildRecap)buildRecap.onclick=async()=>{
      try{const r=await api('/api/campaigns/'+encodeURIComponent(id)+'/recap',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});$('recap-out').innerHTML='<div class="notice"><pre>'+escapeHtml(r.text)+'</pre></div>';status('campaign-status','Итоги собраны и сохранены.','ok');}
      catch(e){status('campaign-status',e.message,'error');}
    };
    const exportPackage=$('export-package');
    if(exportPackage)exportPackage.onclick=async()=>{
      try{const r=await api('/api/campaigns/'+encodeURIComponent(id)+'/package?include_history=1&include_characters=0');const blob=new Blob([JSON.stringify(r,null,2)],{type:'application/json'});const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download='campaign-package.json';a.click();URL.revokeObjectURL(a.href);status('campaign-status','Пакет кампании скачан (мир и история, без личных листов персонажей).','ok');}
      catch(e){status('campaign-status',e.message,'error');}
    };
    const importPackage=$('import-package');
    if(importPackage)importPackage.onclick=async()=>{
      let pkg;try{pkg=JSON.parse($('import-package-text').value);}catch(e){status('campaign-status','JSON пакета не разбирается: '+e.message,'error');return;}
      try{const r=await api('/api/campaigns/import-package',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({package:pkg,name:$('import-package-name').value||null,peer_id:$('import-package-peer').value||null})});status('campaign-status','Кампания импортирована: '+r.name+' (локаций '+r.locations+', NPC '+r.npcs+').','ok');await loadCampaigns();await openCampaign(r.id);}
      catch(e){status('campaign-status',e.message,'error');}
    };
    document.querySelectorAll('[data-faction-delta]').forEach(btn=>btn.onclick=async()=>{
      try{await api('/api/campaigns/'+encodeURIComponent(id)+'/factions',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'adjust',id:Number(btn.dataset.fid),delta:Number(btn.dataset.factionDelta)})});await openCampaign(id);}
      catch(e){status('campaign-status',e.message,'error');}
    });
    document.querySelectorAll('[data-faction-del]').forEach(btn=>btn.onclick=async()=>{
      if(!confirm('Удалить эти часы фракций?'))return;
      try{await api('/api/campaigns/'+encodeURIComponent(id)+'/factions',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'delete',id:Number(btn.dataset.factionDel)})});await openCampaign(id);}
      catch(e){status('campaign-status',e.message,'error');}
    });
    const factionAdd=$('faction-add');
    if(factionAdd)factionAdd.onclick=async()=>{
      try{await api('/api/campaigns/'+encodeURIComponent(id)+'/factions',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'create',name:$('faction-name').value,total:Number($('faction-total').value)||6,note:$('faction-note').value})});await openCampaign(id);}
      catch(e){status('campaign-status',e.message,'error');}
    };
    const bind=$('bind-campaign');
    if(bind)bind.onclick=async()=>{
      try{const result=await api('/api/campaigns/'+encodeURIComponent(id)+'/bind',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({peer_id:$('bind-peer').value})});status('campaign-status',result.context_reset?'Кампания активирована. История каждой кампании сохранена отдельно.':'Эта кампания уже была активна в указанной беседе.','ok');await openCampaign(id);}
      catch(e){status('campaign-status',e.message,'error');}
    };
    const assign=$('assign-character');
    if(assign)assign.onclick=async()=>{
      const characterId=$('campaign-character-select').value;
      if(!characterId){status('campaign-status','Выбери персонажа.','error');return;}
      try{await api('/api/campaigns/'+encodeURIComponent(id)+'/characters/assign',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({character_id:characterId})});status('campaign-status','Персонаж назначен кампании. Его состояние будет отдельным от других кампаний.','ok');await openCampaign(id);}
      catch(e){status('campaign-status',e.message,'error');}
    };
    document.querySelectorAll('[data-unassign]').forEach(button=>button.onclick=async()=>{
      try{await api('/api/campaigns/'+encodeURIComponent(id)+'/characters/unassign',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({character_id:button.dataset.unassign})});status('campaign-status','Персонаж убран из состава кампании.','ok');await openCampaign(id);}
      catch(e){status('campaign-status',e.message,'error');}
    });
    const createLocationButton=$('create-location');
    if(createLocationButton)createLocationButton.onclick=async()=>{
      try{await api('/api/campaigns/'+encodeURIComponent(id)+'/locations',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:$('new-location-name').value,description:$('new-location-description').value})});status('campaign-status','Локация создана.','ok');await openCampaign(id);}
      catch(e){status('campaign-status',e.message,'error');}
    };
    document.querySelectorAll('[data-save-location]').forEach(button=>button.onclick=async()=>{
      const i=Number(button.dataset.saveLocation), location=c.locations[i];
      let connections;
      try{connections=JSON.parse($('location-connections-'+i).value||'[]');if(!Array.isArray(connections))throw new Error('Переходы должны быть JSON-массивом.');}
      catch(e){status('campaign-status',e.message,'error');return;}
      try{await api('/api/campaigns/'+encodeURIComponent(id)+'/locations/'+encodeURIComponent(location.name),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:$('location-name-'+i).value,description:$('location-description-'+i).value,arrival_hook:location.arrival_hook||'',connections})});status('campaign-status','Локация обновлена.','ok');await openCampaign(id);}
      catch(e){status('campaign-status',e.message,'error');}
    });
    const createNpcButton=$('create-npc');
    if(createNpcButton)createNpcButton.onclick=async()=>{
      try{await api('/api/campaigns/'+encodeURIComponent(id)+'/npcs',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:$('new-npc-name').value,description:$('new-npc-description').value,personality:$('new-npc-personality').value})});status('campaign-status','NPC создан.','ok');await openCampaign(id);}
      catch(e){status('campaign-status',e.message,'error');}
    };
    $('npc-list').innerHTML='';
    c.npcs.forEach(n=>{
      const b=document.createElement('button');
      b.className=String(n.id)===String(selectedNpc)?'selected':'';
      b.textContent=n.name+' · HP '+n.hp+'/'+n.max_hp+' · КД '+n.ac+' · '+n.disposition;
      b.onclick=()=>openNpc(n);
      $('npc-list').appendChild(b);
    });
  }catch(e){status('campaign-status',e.message,'error');}
}
function openNpc(n){
 selectedNpc=n.id;
 $('npc-editor').innerHTML='<h3>'+escapeHtml(n.name)+'</h3><div class="grid"><div class="field"><label>Имя</label><input id="npc-name" value="'+escapeHtml(n.name)+'"></div><div class="field"><label>Раса</label><input id="npc-race" value="'+escapeHtml(n.race)+'"></div><div class="field"><label>Класс</label><input id="npc-class" value="'+escapeHtml(n.char_class||'')+'"></div><div class="field"><label>Уровень</label><input type="number" id="npc-level" min="1" max="20" value="'+n.level+'"></div><div class="field"><label>Текущие HP</label><input type="number" id="npc-hp" min="0" value="'+n.hp+'"></div><div class="field"><label>Максимум HP</label><input type="number" id="npc-maxhp" min="1" value="'+n.max_hp+'"></div><div class="field"><label>Класс защиты</label><input type="number" id="npc-ac" min="0" max="50" value="'+n.ac+'"></div><div class="field"><label>Отношение</label><select id="npc-disposition">'+['hostile','unfriendly','neutral','friendly','allied'].map(x=>'<option '+(x===n.disposition?'selected':'')+'>'+x+'</option>').join('')+'</select></div></div><label>Характеристики</label>'+statInputs('npc',n.ability_scores)+'<div class="field"><label>Описание</label><textarea id="npc-description">'+escapeHtml(n.description)+'</textarea></div><div class="field"><label>Характер и манера поведения</label><textarea id="npc-personality">'+escapeHtml(n.personality)+'</textarea></div><div class="field"><label>Цель NPC</label><textarea id="npc-goal">'+escapeHtml(n.goal||'')+'</textarea></div><div class="field"><label>Статблок (JSON движка; пусто — без боевого блока)</label><textarea id="npc-statblock" style="min-height:80px">'+escapeHtml(n.stat_block?JSON.stringify(n.stat_block):'')+'</textarea></div><div class="field"><label>Локация</label><input id="npc-location" value="'+escapeHtml(n.location_name||'')+'"></div><button class="btn primary" id="save-npc">Сохранить NPC</button>';
 $('save-npc').onclick=async()=>{const body={name:$('npc-name').value,race:$('npc-race').value,char_class:$('npc-class').value,level:$('npc-level').value,hp:$('npc-hp').value,max_hp:$('npc-maxhp').value,ac:$('npc-ac').value,disposition:$('npc-disposition').value,description:$('npc-description').value,personality:$('npc-personality').value,goal:$('npc-goal').value,stat_block:(()=>{const t=$('npc-statblock').value.trim();return t?JSON.parse(t):null;})(),location_name:$('npc-location').value,ability_scores:Object.fromEntries(['STR','DEX','CON','INT','WIS','CHA'].map(k=>[k,$('npc-'+k).value]))};try{await api('/api/npcs/'+n.id,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});status('campaign-status','Характеристики '+body.name+' сохранены. Для уже открытой игровой сессии обновления вступят в силу после её перезагрузки.','ok');await openCampaign(selectedCampaign);}catch(e){status('campaign-status',e.message,'error');}};
}
async function loadCharacters(){
 try{
  const r=await api('/api/characters');
  $('character-list').innerHTML='';
  if(!r.characters.length)$('character-list').innerHTML='<div class="sheet-empty-list">Импортированных персонажей пока нет.</div>';
  r.characters.forEach(c=>{
   const b=document.createElement('button');
   b.className=String(c.id)===String(selectedCharacter)?'selected':'';
   const avatar=c.portrait_url?'<img src="'+escapeHtml(c.portrait_url)+'" alt="">':escapeHtml((c.name||'?').trim().slice(0,1).toUpperCase());
   b.innerHTML='<span class="roster-entry"><span class="roster-avatar">'+avatar+'</span><span class="roster-copy"><strong>'+escapeHtml(c.name)+'</strong><span class="roster-sub">'+escapeHtml(c.char_class||'Класс не указан')+' · ур. '+escapeHtml(c.level||'?')+'</span><span class="roster-sub">❤ '+c.hp+'/'+c.max_hp+' · КД '+(c.ac||'—')+'</span></span></span>';
   b.onclick=()=>openCharacter(c);
   $('character-list').appendChild(b);
  });
  status('character-status','Персонажей: '+r.characters.length,'ok');
  await loadArchivedCharacters();
 }catch(e){status('character-status',e.message,'error');}
}
async function loadArchivedCharacters(){
 try{
  const r=await api('/api/characters/archived');
  const box=$('archived-list'); if(!box)return; box.innerHTML='';
  if(!r.characters.length){box.innerHTML='<div class="sheet-empty-list">Архив пуст.</div>';return;}
  r.characters.forEach(c=>{
   const d=document.createElement('div'); d.className='notice';
   d.innerHTML='<b>'+escapeHtml(c.name)+'</b><div class="small muted">ID '+c.id+' · VK '+c.vk_user_id+'</div>';
   const b=document.createElement('button'); b.className='btn'; b.textContent='Восстановить';
   b.onclick=async()=>{try{await api('/api/characters/'+c.id+'/restore',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});status('character-status','«'+c.name+'» восстановлен из архива. Состояние кампаний сохранено.','ok');await loadCharacters();}catch(e){status('character-status',e.message,'error');}};
   d.appendChild(b); box.appendChild(d);
  });
 }catch(e){}
}
function displayValue(value, fallback='—'){return value===null||value===undefined||value===''?fallback:String(value);}
function modText(value){if(value===null||value===undefined||value==='')return '—';const n=Number(value);return (n>0?'+':'')+n;}
function listEmpty(text){return '<div class="sheet-empty-list">'+escapeHtml(text)+'</div>';}
function sheetCards(title, lines){
 if(!lines||!lines.length)return '<h3>'+escapeHtml(title)+'</h3>'+listEmpty('В карточке нет распознанных данных для этого раздела.');
 return '<h3>'+escapeHtml(title)+'</h3><div class="sheet-card-grid">'+lines.map((line,i)=>'<article class="sheet-card"><h4>'+escapeHtml(line.title||line.name||('Запись '+(i+1)))+'</h4>'+(line.subtitle?'<p>'+escapeHtml(line.subtitle)+'</p>':'')+(line.text?'<p>'+escapeHtml(line.text)+'</p>':'')+'</article>').join('')+'</div>';
}
function renderCharacterSheet(c){
 const hp=Math.max(0,Number(c.hp)||0), maxHp=Math.max(0,Number(c.max_hp)||0);
 const percent=maxHp?Math.max(0,Math.min(100,hp/maxHp*100)):0;
 const abilityOrder=[['STR','СИЛ'],['DEX','ЛОВ'],['CON','ТЕЛ'],['INT','ИНТ'],['WIS','МДР'],['CHA','ХАР']];
 const abilityHtml=abilityOrder.map(([key,label])=>{
  const ability=c.ability_scores?.[key]||{};
  return '<div class="sheet-ability"><span>'+label+'</span><strong>'+displayValue(ability.score)+'</strong><em>'+modText(ability.modifier)+'</em></div>';
 }).join('');
 const avatar=c.portrait_url
  ? '<img src="'+escapeHtml(c.portrait_url)+'" alt="Портрет '+escapeHtml(c.name)+'">'
  : '<span>'+escapeHtml((c.name||'?').trim().slice(0,1).toUpperCase())+'</span>';
 const conditions=(c.conditions||[]).map(x=>'<span class="sheet-state">'+escapeHtml(x)+'</span>').join('');
 let pendingHtml='';
 if(c.levelup_pending&&c.levelup_pending.length){
  const ch=c.levelup_pending[0];
  const abOpts=sel=>abilityOrder.map(([code,label])=>'<option '+(code===sel?'selected':'')+' value="'+code+'">'+escapeHtml(label)+' ('+code+')</option>').join('');
  const featBtns=[['Крепкий','+1 ТЕЛ, +2 HP/уровень'],['Бдительный','+5 к инициативе'],['Атлет','+1 СИЛ'],['Острый ум','+1 ИНТ']].map(([n,d])=>'<button class="btn" data-lu="feat" data-feat="'+escapeHtml(n)+'" title="'+escapeHtml(d)+'">Черта: '+escapeHtml(n)+'</button>').join('');
  pendingHtml='<div class="notice" style="border-color:#87683c;background:#2a2118;margin:12px 16px 0"><b>⬆ Улучшение характеристики за '+ch.level+' уровень</b><div class="row" style="margin-top:8px;align-items:end"><label>+2 <select id="lu-a2">'+abOpts('STR')+'</select></label><button class="btn primary" data-lu="asi2">Применить +2</button><label>+1 <select id="lu-a1a">'+abOpts('STR')+'</select></label><label>+1 <select id="lu-a1b">'+abOpts('CON')+'</select></label><button class="btn" data-lu="split">Применить +1/+1</button></div><div class="row" style="margin-top:8px"><span class="muted small">Или черта:</span>'+featBtns+'</div><div class="muted small">В VK то же самое: /уровень выбрать +2 СИЛ</div></div>';
 }
 $('character-editor').innerHTML=
  '<div class="sheet-shell">'+
   '<div class="sheet-head"><div class="sheet-avatar">'+avatar+'</div><div class="sheet-identity"><h2>'+escapeHtml(c.name)+' <span class="sheet-level">'+escapeHtml(c.level||'?')+'</span></h2><div class="subline">'+escapeHtml(c.char_class)+(c.subclass?' · '+escapeHtml(c.subclass):'')+'</div><div class="sheet-head-meta"><span class="sheet-chip">'+escapeHtml(c.race)+'</span><span class="sheet-chip">'+escapeHtml(c.background)+'</span>'+(c.alignment?'<span class="sheet-chip">'+escapeHtml(c.alignment)+'</span>':'')+'</div><div class="portrait-actions"><label class="portrait-upload">📷 Загрузить фото<input id="portrait-file" type="file" accept="image/jpeg,image/png,image/webp"></label>'+(c.portrait_url?'<button class="btn portrait-remove" id="remove-portrait">Убрать фото</button>':'')+'<button class="btn portrait-remove" id="generate-illustration">🎨 Иллюстрация</button><button class="btn portrait-remove" id="level-up-btn" title="Начислить опыт до следующего уровня">⬆ Повысить уровень</button><span class="muted small">JPG, PNG или WebP · до 8 МБ</span></div></div><button class="btn danger" id="archive-character" title="Переместить персонажа в архив">🗑 В архив</button></div>'+
   pendingHtml+
   '<div class="sheet-hero">'+
    '<div class="sheet-hp"><div class="sheet-hp-top"><div><div class="sheet-hp-value">'+hp+' <small>/ '+(maxHp||'—')+' HP</small></div><div class="sheet-hp-state">'+(maxHp?(hp===maxHp?'Полное здоровье':hp<=0?'Без сознания':'Текущее состояние'):'Максимум HP не распознан')+'</div></div><span class="sheet-chip">♥ Хиты</span></div><div class="sheet-hp-track"><div class="sheet-hp-fill" style="width:'+percent+'%"></div></div></div>'+
    '<div class="sheet-metric"><span>Класс защиты</span><strong>'+displayValue(c.ac)+'</strong></div>'+
    '<div class="sheet-metric"><span>Инициатива</span><strong>'+modText(c.initiative)+'</strong></div>'+
    '<div class="sheet-metric"><span>Скорость</span><strong>'+displayValue(c.speed)+'</strong></div>'+
    '<div class="sheet-metric"><span>Бонус мастерства</span><strong>'+modText(c.proficiency_bonus)+'</strong></div>'+
   '</div>'+
   '<div class="sheet-meta-line"><span class="sheet-chip">👁 Пассивное восприятие: '+displayValue(c.passive_perception)+'</span><span class="sheet-chip">🎲 Кости хитов: '+displayValue(c.hit_dice)+'</span>'+(c.experience!==null?'<span class="sheet-chip">Опыт: '+escapeHtml(c.experience)+'</span>':'')+(c.ruleset?'<span class="sheet-chip">Правила '+escapeHtml(c.ruleset)+'</span>':'')+(c.currency&&Object.values(c.currency).some(v=>Number(v)>0)?'<span class="sheet-chip">💰 '+Object.entries(c.currency).filter(([k,v])=>Number(v)>0).map(([k,v])=>escapeHtml(v)+' '+({gold:'ЗМ',silver:'СМ',copper:'ММ',platinum:'ПМ'}[k]||k)).join(' · ')+'</span>':'')+'</div>'+
   (c.has_shield?'<div class="sheet-meta-line"><span class="sheet-chip">🛡 Щит</span></div>':'')+
   (conditions?'<div class="sheet-states">'+conditions+'</div>':'')+
   (Number(c.temp_hp)>0?'<div class="sheet-states"><span class="sheet-state">Временные HP: '+c.temp_hp+'</span></div>':'')+
   (Number(c.exhaustion)>0?'<div class="sheet-states"><span class="sheet-state">Истощение '+c.exhaustion+'</span></div>':'')+
   '<div class="sheet-abilities">'+abilityHtml+'</div>'+
   '<div class="sheet-workspace"><nav class="sheet-tabs">'+
    [['combat','⚔','Сражения'],['skills','✦','Навыки'],['spells','✧','Заклинания'],['abilities','★','Умения'],['equipment','▣','Снаряжение'],['companions','♧','Спутники'],['stats','⌗','Характеристики'],['notes','☷','Заметки'],['bio','♙','Биография'],['settings','⚙','Настроить']].map(([id,ico,label])=>'<button class="sheet-tab '+(id===selectedCharacterTab?'active':'')+'" data-sheet-tab="'+id+'"><span class="tab-icon">'+ico+'</span>'+label+'</button>').join('')+
   '</nav><div class="sheet-content" id="sheet-content"></div></div>'+
  '</div>';
 renderSheetSection();
 $('character-editor').querySelectorAll('[data-sheet-tab]').forEach(button=>{
  button.addEventListener('click',()=>{
   selectedCharacterTab=button.dataset.sheetTab;
   $('character-editor').querySelectorAll('[data-sheet-tab]').forEach(b=>b.classList.toggle('active',b===button));
   renderSheetSection();
  });
 });
 const portraitInput=$('portrait-file');
 portraitInput.onchange=async()=>{
  const file=portraitInput.files&&portraitInput.files[0];if(!file)return;
  if(file.size>8*1024*1024){status('character-status','Файл больше 8 МБ. Выбери изображение меньшего размера.','error');portraitInput.value='';return;}
  const form=new FormData();form.append('file',file,file.name);portraitInput.disabled=true;
  try{
   await api('/api/characters/'+c.id+'/portrait',{method:'POST',body:form});
   const fresh=await api('/api/characters/'+c.id);selectedCharacterData=fresh.character;renderCharacterSheet(selectedCharacterData);
   status('character-status','Портрет персонажа сохранён.','ok');
  }catch(e){status('character-status',e.message,'error');portraitInput.disabled=false;portraitInput.value='';}
 };
 const generateIllustration=$('generate-illustration');
 if(generateIllustration)generateIllustration.onclick=async()=>{
  generateIllustration.disabled=true;
  try{
   const r=await api('/api/characters/'+c.id+'/illustration',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
   const fresh=await api('/api/characters/'+c.id);selectedCharacterData=fresh.character;renderCharacterSheet(selectedCharacterData);
   status('character-status',r.provider==='ai'?'Иллюстрация сгенерирована моделью и сохранена как портрет.':'Локальная иллюстрация сохранена как портрет. Для нейросетевой генерации задай REALM_IMAGE_API_KEY в .env.','ok');
  }catch(e){status('character-status',e.message,'error');generateIllustration.disabled=false;}
 };
 document.querySelectorAll('[data-lu]').forEach(btn=>btn.onclick=async()=>{
  let selection='';
  if(btn.dataset.lu==='asi2')selection='+2 '+$('lu-a2').value;
  else if(btn.dataset.lu==='split')selection='+1 '+$('lu-a1a').value+' '+$('lu-a1b').value;
  else selection='черта '+btn.dataset.feat;
  btn.disabled=true;
  try{
   const r=await api('/api/characters/'+c.id+'/levelup/apply',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({selection:selection})});
   if(r.character){selectedCharacterData=r.character;renderCharacterSheet(selectedCharacterData);}
   status('character-status',r.message,'ok');
  }catch(e){status('character-status',e.message,'error');btn.disabled=false;}
 });
 const levelUpBtn=$('level-up-btn');
 if(levelUpBtn)levelUpBtn.onclick=async()=>{
  levelUpBtn.disabled=true;
  try{
   const r=await api('/api/characters/'+c.id+'/levelup/next',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
   if(r.character){selectedCharacterData=r.character;renderCharacterSheet(selectedCharacterData);}
   status('character-status',r.message,'ok');
  }catch(e){status('character-status',e.message,'error');levelUpBtn.disabled=false;}
 };
 const removePortrait=$('remove-portrait');
 if(removePortrait)removePortrait.onclick=async()=>{
  if(!confirm('Убрать загруженный портрет персонажа?'))return;
  removePortrait.disabled=true;
  try{
   await api('/api/characters/'+c.id+'/portrait/remove',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
   const fresh=await api('/api/characters/'+c.id);selectedCharacterData=fresh.character;renderCharacterSheet(selectedCharacterData);
   status('character-status','Портрет удалён.','ok');
  }catch(e){status('character-status',e.message,'error');removePortrait.disabled=false;}
 };
 $('archive-character').onclick=async()=>{
  if(!confirm('Переместить персонажа «'+c.name+'» в архив?'))return;
  const typed=prompt('Для подтверждения введи точное имя персонажа: '+c.name);
  if(typed===null)return;
  if(typed.trim()!==c.name){
   status('character-status','Имя не совпадает. Персонаж не удалён.','error');
   return;
  }
  try{
   const result=await api('/api/characters/'+c.id+'/archive',{
    method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({confirm_name:typed.trim()})
   });
   selectedCharacter=null;
   selectedCharacterData=null;
   await loadCharacters();
   $('character-editor').innerHTML='<div class="sheet-empty"><div><div style="font-size:34px;margin-bottom:8px">📦</div><strong>Персонаж перемещён в архив</strong><div class="small" style="margin-top:5px">Исходная карточка сохранена и больше не отображается среди активных героев.</div></div></div>';
   status('character-status','«'+result.name+'» перемещён в архив.','ok');
  }catch(e){status('character-status',e.message,'error');}
 };
}
function openFeatureDetail(f){
 if(!f)return;
 const modal=$('feature-modal');if(!modal)return;
 $('feature-modal-title').textContent=f.name||'Подробности';
 $('feature-modal-meta').textContent=[f.source,f.level?'ур. '+f.level:'',f.meta].filter(Boolean).join(' · ');
 $('feature-modal-desc').textContent=f.description||'Описание не указано.';
 modal.style.display='flex';
}
document.addEventListener('click',e=>{
 const modal=$('feature-modal');
 if(e.target===$('feature-modal-close')||e.target===modal){if(modal)modal.style.display='none';return;}
 const fc=e.target.closest('[data-feature-idx]');
 if(fc&&selectedCharacterData){openFeatureDetail((selectedCharacterData.feature_details||[])[Number(fc.dataset.featureIdx)]);return;}
 const ac=e.target.closest('[data-attack-idx]');
 if(ac&&selectedCharacterData){const a=(selectedCharacterData.attacks||[])[Number(ac.dataset.attackIdx)];if(a)openFeatureDetail({name:a.name,meta:'Атака',description:'Бонус атаки: '+(a.attack_bonus===null?'не распознан':modText(a.attack_bonus))+'\nУрон: '+(a.damage||'не указан')+(a.damage_type?' · '+a.damage_type:'')+(a.notes?'\n'+a.notes:'')});return;}
 const sc=e.target.closest('[data-skill-idx]');
 if(sc&&selectedCharacterData){const s=(selectedCharacterData.skills||[])[Number(sc.dataset.skillIdx)];if(s)openFeatureDetail({name:s.name,meta:'Навык · '+s.ability,description:'Бонус: '+modText(s.bonus)+(s.expertise?' (экспертиза)':s.proficient?' (владение)':'')});return;}
});
function renderSheetSection(){
 const c=selectedCharacterData;
 if(!c)return;
 const root=$('sheet-content');
 if(selectedCharacterTab==='combat'){
  const attackCards=(c.attacks||[]).map((a,i)=>'<article class="sheet-card" data-attack-idx="'+i+'" style="cursor:pointer" title="Подробнее"><h4>'+escapeHtml(a.name)+'</h4><div class="sheet-card-value">'+(a.attack_bonus===null?'Бонус не распознан':modText(a.attack_bonus))+'</div><p>Урон: '+escapeHtml(a.damage||'не указан')+(a.damage_type?' · '+escapeHtml(a.damage_type):'')+'</p>'+(a.notes?'<p>'+escapeHtml(a.notes)+'</p>':'')+'</article>');
  const saves=(c.saving_throws||[]).map(s=>'<div class="sheet-row"><span>'+escapeHtml(s.name)+'</span><strong>'+modText(s.bonus)+'</strong></div>').join('');
  const combatFeatures=(c.feature_details||[]).map((f,i)=>'<article class="sheet-card" data-feature-idx="'+i+'" style="cursor:pointer" title="Подробнее"><div class="sheet-section-head"><h4>'+escapeHtml(f.name)+'</h4><span class="sheet-count">'+escapeHtml(f.source||'')+(f.level?' · ур. '+f.level:'')+'</span></div><p>'+escapeHtml(f.description||'')+'</p></article>').join('');
  root.innerHTML='<div class="sheet-section-head"><h3>Сражения</h3><span class="sheet-count">'+(c.attacks||[]).length+' атак</span></div>'+
   (attackCards.length?'<div class="sheet-card-grid">'+attackCards.join('')+'</div>':listEmpty('Атаки не распознаны в PDF-карточке.'))+
   '<h3 style="margin-top:18px">Спасброски</h3>'+(saves?'<div class="sheet-list">'+saves+'</div>':listEmpty('Бонусы спасбросков в карточке не указаны.'))+
   ((c.weapon_masteries||[]).length?'<h3 style="margin-top:18px">Мастерство оружия</h3><div class="sheet-tag-list">'+c.weapon_masteries.map(x=>'<span class="sheet-tag">'+escapeHtml(x)+'</span>').join('')+'</div>':'')+
   (combatFeatures?'<h3 style="margin-top:18px">Боевые умения</h3><div class="sheet-card-grid">'+combatFeatures+'</div><div class="muted small">Полный список особенностей — во вкладке «Умения». В VK-бою активируемые умения вызываются командами боя (например, /бой ярость).</div>':'')+
   '<div class="sheet-card-grid" style="margin-top:12px"><article class="sheet-card"><h4>Кости хитов</h4><div class="sheet-card-value">'+escapeHtml(displayValue(c.hit_dice))+'</div></article><article class="sheet-card"><h4>Класс защиты</h4><div class="sheet-card-value">'+escapeHtml(displayValue(c.ac))+'</div></article></div>';
 }else if(selectedCharacterTab==='skills'){
  const rows=(c.skills||[]).map((s,i)=>'<div class="sheet-row" data-skill-idx="'+i+'" style="cursor:pointer" title="Подробнее" data-skill-name="'+escapeHtml(s.name.toLowerCase())+'"><span>'+escapeHtml(s.name)+' <small class="muted">· '+escapeHtml(s.ability)+'</small> '+(s.expertise?'<span class="sheet-chip">Экспертиза</span>':s.proficient?'<span class="sheet-chip">Владение</span>':'')+'</span><strong>'+modText(s.bonus)+'</strong></div>').join('');
  root.innerHTML='<div class="sheet-section-head"><h3>Навыки</h3><span class="sheet-count">18 навыков</span></div><input class="sheet-filter" id="skill-filter" placeholder="Поиск навыка…" value="'+escapeHtml(skillFilter)+'"><div class="sheet-list" id="skill-list">'+(rows||listEmpty('Бонусы навыков не распознаны.'))+'</div>';
  const filter=$('skill-filter');
  filter.addEventListener('input',()=>{
   skillFilter=filter.value.toLowerCase();
   $('skill-list').querySelectorAll('[data-skill-name]').forEach(row=>row.style.display=row.dataset.skillName.includes(skillFilter)?'flex':'none');
  });
 }else if(selectedCharacterTab==='spells'){
  const spells=(c.spells||[]).map(s=>'<div class="sheet-row"><span>'+escapeHtml(s)+'</span><strong>✧</strong></div>').join('');
  const slots=(c.spell_slots||[]).map((count,index)=>({level:index+1,total:Number(count)||0,used:Number((c.used_slots||[])[index])||0})).filter(x=>x.total>0);
  const slotHtml=slots.map(x=>'<div class="sheet-card"><h4>Ячейки '+x.level+' уровня</h4><div class="sheet-card-value">'+Math.max(0,x.total-x.used)+' / '+x.total+'</div></div>').join('');
  root.innerHTML='<div class="sheet-section-head"><h3>Заклинания</h3><span class="sheet-count">'+(c.spells||[]).length+' записей</span></div>'+(slotHtml?'<h3>Ячейки заклинаний</h3><div class="sheet-card-grid">'+slotHtml+'</div>':'')+(spells?'<h3 style="margin-top:16px">Известные и подготовленные</h3><div class="sheet-list">'+spells+'</div>':listEmpty('В экспорте Dice20 заклинания не указаны.'));
 }else if(selectedCharacterTab==='abilities'){
  const resources=(c.resources||[]).map(r=>'<article class="sheet-card"><h4>'+escapeHtml(r.name)+'</h4><div class="sheet-card-value">'+(r.current===null?'—':escapeHtml(r.current))+(r.max===null?'':' / '+escapeHtml(r.max))+'</div>'+(r.restore_on?'<p>Восстановление: '+escapeHtml(r.restore_on==='short'?'короткий отдых':r.restore_on==='long'?'долгий отдых':r.restore_on)+'</p>':'')+(r.display_as==='attacks'?'<p>Атак за действие</p>':'')+'</article>').join('');
  const detailed=(c.feature_details||[]).map((f,i)=>'<article class="sheet-card" data-feature-idx="'+i+'" style="cursor:pointer" title="Подробнее"><div class="sheet-section-head"><h4>'+escapeHtml(f.name)+'</h4><span class="sheet-count">'+escapeHtml(f.source||'')+(f.level?' · ур. '+f.level:'')+'</span></div><p>'+escapeHtml(f.description||'Описание не указано.')+'</p>'+(f.activation&&f.activation.length?'<p>Активация: '+f.activation.map(escapeHtml).join(', ')+'</p>':'')+'</article>').join('');
  const blocks=[
   ['Классовые умения',c.features],
   ['Расовые особенности',c.racial_traits],
   ['Черты',c.feats]
  ];
  const blockHtml=(detailed?'<h3 style="margin-top:17px">Полный список особенностей</h3><div class="sheet-card-grid">'+detailed+'</div>':'')+blocks.map(([title,items])=>'<h3 style="margin-top:17px">'+title+'</h3>'+((items||[]).length?'<div class="sheet-list">'+items.map(x=>'<div class="sheet-row"><span>'+escapeHtml(x)+'</span></div>').join('')+'</div>':listEmpty('Нет распознанных записей.'))).join('');
  const customForm='<article class="sheet-card"><h4>✏️ Своё умение</h4><div class="sheet-edit-grid"><div class="field"><label>Название</label><input id="ca-name" placeholder="Например, Пламя сердца"></div><div class="field"><label>Эффект</label><select id="ca-preset"><option value="flavor">Без механики (только текст)</option><option value="resistance">Сопротивление урону</option><option value="skill">Владение навыком</option><option value="darkvision">Тёмное зрение</option><option value="bonus_damage">Бонус к урону в мили</option></select></div></div><div class="field"><label>Описание</label><textarea id="ca-desc" style="min-height:55px"></textarea></div><div class="field"><label>Значение (тип урона / навык / футы / число)</label><input id="ca-value" placeholder="огонь · Восприятие · 60 · 2"></div><button class="btn primary" id="ca-add">Добавить умение</button></article>';
  root.innerHTML='<div class="sheet-section-head"><h3>Умения</h3><span class="sheet-count">'+(c.features.length+c.racial_traits.length+c.feats.length)+' записей</span></div>'+customForm+'<h3 style="margin-top:16px">Ресурсы</h3>'+(resources?'<div class="sheet-card-grid">'+resources+'</div>':listEmpty('Счётчики ограниченных умений пока не найдены в данных персонажа.'))+blockHtml;
  $('ca-add').onclick=async()=>{
   const body={name:$('ca-name').value.trim(),description:$('ca-desc').value.trim(),preset:$('ca-preset').value,value:$('ca-value').value.trim()};
   if(!body.name){status('character-status','Укажи название умения.','error');return;}
   try{
    const r=await api('/api/characters/'+c.id+'/custom-feature',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    if(r.character)selectedCharacterData=r.character;
    renderCharacterSheet(selectedCharacterData);
    status('character-status','Своё умение «'+body.name+'» добавлено. Оно появится в списке умений и будет работать с выбранным эффектом.','ok');
   }catch(e){status('character-status',e.message,'error');}
  };
 }else if(selectedCharacterTab==='equipment'){
  const inventoryItems=c.inventory_items||[];
  const itemRows=inventoryItems.map(item=>'<article class="sheet-card"><div class="sheet-section-head"><h4>'+escapeHtml(item.name)+'</h4><span class="sheet-count">×'+escapeHtml(item.quantity||1)+'</span></div><p>'+escapeHtml(({weapon:'Оружие',armor:'Доспех',tool:'Инструмент',gear:'Снаряжение',other:'Другое'}[item.category]||item.category||'Предмет'))+(item.equipped?' · экипировано':'')+'</p>'+(item.damage?'<p>Урон: '+escapeHtml(item.damage)+(item.damage_type?' · '+escapeHtml(item.damage_type):'')+'</p>':'')+(item.ac_value!==null&&item.ac_value!==undefined?'<p>КЗ: '+escapeHtml(item.ac_value)+'</p>':'')+(item.weight!==null&&item.weight!==undefined?'<p>Вес: '+escapeHtml(item.weight)+'</p>':'')+(item.cost?'<p>Цена: '+escapeHtml(item.cost)+'</p>':'')+((item.properties||[]).length?'<p>'+item.properties.map(escapeHtml).join(' · ')+'</p>':'')+'</article>').join('');
  const equip=(c.equipment||[]).map(x=>'<div class="sheet-row"><span>'+escapeHtml(x)+'</span><strong>▣</strong></div>').join('');
  const extra=(c.extra_inventory||[]).map(x=>'<div class="sheet-row"><span>'+escapeHtml(x)+'</span><span class="sheet-chip">Подобрано</span></div>').join('');
  root.innerHTML='<h3>Инвентарь персонажа</h3>'+(itemRows?'<div class="sheet-card-grid">'+itemRows+'</div>':equip?'<div class="sheet-list">'+equip+'</div>':listEmpty('Снаряжение не распознано.'))+'<h3 style="margin-top:18px">Дополнительный инвентарь из VK</h3>'+(extra?'<div class="sheet-list">'+extra+'</div>':listEmpty('Пока нет дополнительных предметов.'))+'<h3 style="margin-top:18px">Языки</h3><div class="sheet-tag-list">'+(c.languages||[]).map(x=>'<span class="sheet-tag">'+escapeHtml(x)+'</span>').join('')+'</div>';
 }else if(selectedCharacterTab==='companions'){
  const companions=(c.creatures||[]).map(item=>{
   const profile=item.profile||{};
   return '<article class="sheet-card"><div class="sheet-section-head"><h4>'+escapeHtml(item.name)+'</h4><span class="sheet-chip">'+(item.active?'Активен':'Неактивен')+'</span></div><p>'+escapeHtml(profile.type||item.kind||'Существо')+' · '+escapeHtml(profile.size||'Размер не указан')+'</p><div class="sheet-card-value">HP '+displayValue(item.current_hp)+' · КД '+displayValue(profile.ac)+'</div><p>Скорость: '+escapeHtml(profile.speed||'—')+' · Опасность: '+escapeHtml(profile.cr||'—')+'</p>'+(profile.senses?'<p>Чувства: '+escapeHtml(profile.senses)+'</p>':'')+'</article>';
  }).join('');
  root.innerHTML='<div class="sheet-section-head"><h3>Спутники и существа</h3><span class="sheet-count">'+(c.creatures||[]).length+' записей</span></div>'+(companions?'<div class="sheet-card-grid">'+companions+'</div>':listEmpty('В экспорте персонажа нет спутников или призванных существ.'));
 }else if(selectedCharacterTab==='stats'){
  const cards=Object.entries(c.ability_scores||{}).map(([code,a])=>'<article class="sheet-card"><h4>'+escapeHtml(a.label)+' · '+code+'</h4><div class="sheet-card-value">'+displayValue(a.score)+'</div><p>Модификатор: '+modText(a.modifier)+'</p></article>').join('');
  const hitDiceTrackers=(c.hit_dice_tracker||[]).map(entry=>{
   const marks=Array.from({length:entry.total},(_,index)=>{
    const marked=index<entry.used;
    return '<button type="button" data-hit-dice-class="'+escapeHtml(entry.class_id)+'" data-hit-dice-index="'+index+'" title="'+(marked?'Снять отметку':'Отметить использованную кость')+'" style="width:30px;height:30px;border-radius:50%;border:1px solid '+(marked?'#b66a55':'var(--line)')+';background:'+(marked?'#633c38':'var(--panel2)')+';color:var(--text);font-weight:700;cursor:pointer">'+(marked?'✓':'○')+'</button>';
   }).join('');
   return '<article class="sheet-card"><div class="sheet-section-head"><h4>Кости хитов · '+escapeHtml(entry.class_name||'Основной класс')+'</h4><span class="sheet-count">'+entry.used+' / '+entry.total+' использовано</span></div><p class="muted small">'+escapeHtml(entry.die)+' · нажми на кружок, чтобы отметить или снять использование</p><div style="display:flex;flex-wrap:wrap;gap:7px">'+marks+'</div></article>';
  }).join('');
  root.innerHTML='<h3>Характеристики</h3><div class="sheet-card-grid">'+cards+'</div><h3 style="margin-top:18px">Производные показатели</h3><div class="sheet-card-grid">'+[
   ['Бонус мастерства',modText(c.proficiency_bonus)],['Инициатива',modText(c.initiative)],['Скорость',displayValue(c.speed)],['Пассивное восприятие',displayValue(c.passive_perception)],['Кости хитов',displayValue(c.hit_dice)],['КД',displayValue(c.ac)]
  ].map(([k,v])=>'<article class="sheet-card"><h4>'+k+'</h4><div class="sheet-card-value">'+escapeHtml(v)+'</div></article>').join('')+'</div>'+
  (hitDiceTrackers?'<h3 style="margin-top:18px">Учёт использованных костей хитов</h3><div class="sheet-card-grid">'+hitDiceTrackers+'</div>':'');
  root.querySelectorAll('[data-hit-dice-index]').forEach(button=>{
   button.onclick=async()=>{
    const entry=(c.hit_dice_tracker||[]).find(item=>item.class_id===button.dataset.hitDiceClass);
    if(!entry)return;
    const index=Number(button.dataset.hitDiceIndex);
    const nextUsed=index<entry.used?entry.used-1:entry.used+1;
    button.disabled=true;
    try{
     await api('/api/characters/'+c.id+'/hit-dice',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({class_id:entry.class_id,used:nextUsed})});
     const fresh=await api('/api/characters/'+c.id);
     selectedCharacterData=fresh.character;
     renderSheetSection();
     status('character-status','Использованные кости хитов сохранены.','ok');
    }catch(e){button.disabled=false;status('character-status',e.message,'error');}
   };
  });
 }else if(selectedCharacterTab==='notes'){
  const history=(c.level_history||[]).map(item=>{
   const level=displayValue(item.totalLevel||item.level||item.classLevel);
   const className=typeof item.class==='object'?(item.class.name||item.class.id):item.class;
   const increase=item.abilityIncreases&&Object.keys(item.abilityIncreases).length
    ? ' · характеристики: '+Object.entries(item.abilityIncreases).map(([k,v])=>k+' '+(Number(v)>0?'+':'')+v).join(', ')
    : '';
   return '<div class="sheet-row"><span>Уровень '+escapeHtml(level)+(className?' · '+escapeHtml(className):'')+escapeHtml(increase)+'</span><strong>↗</strong></div>';
  }).join('');
  root.innerHTML='<h3>Заметки</h3>'+((c.notes||[]).length?'<div class="sheet-list">'+c.notes.map(x=>'<div class="sheet-card"><p>'+escapeHtml(x)+'</p></div>').join('')+'</div>':listEmpty('Заметок в карточке пока нет.'))+'<h3 style="margin-top:18px">История развития</h3>'+(history?'<div class="sheet-list">'+history+'</div>':listEmpty('История уровней не включена в экспорт.'));
 }else if(selectedCharacterTab==='bio'){
  const bio=(c.biography||[]).map(x=>'<div class="sheet-card"><p>'+escapeHtml(x)+'</p></div>').join('');
  root.innerHTML='<h3>Биография</h3><div class="sheet-card-grid"><article class="sheet-card"><h4>Предыстория</h4><p>'+escapeHtml(c.background)+'</p></article><article class="sheet-card"><h4>Мировоззрение</h4><p>'+escapeHtml(c.alignment||'Не указано')+'</p></article></div><h3 style="margin-top:18px">История персонажа</h3>'+(bio||listEmpty('Биография не была извлечена из листа.'));
 }else if(selectedCharacterTab==='settings'){
  const scores=Object.fromEntries(Object.entries(c.ability_scores||{}).map(([k,v])=>[k,v.score??10]));
  root.innerHTML='<h3>Настройки персонажа</h3><p class="muted small">Изменения сохраняются в campaign.db. Остальные разделы остаются основанными на исходных данных PDF.</p>'+
   '<div class="sheet-edit-grid">'+
   '<div class="field"><label>Имя</label><input id="ch-name" value="'+escapeHtml(c.name)+'"></div>'+
   '<div class="field"><label>Класс</label><input id="ch-class" value="'+escapeHtml(c.char_class)+'"></div>'+
   '<div class="field"><label>Подкласс</label><input id="ch-subclass" value="'+escapeHtml(c.subclass)+'" disabled></div>'+
   '<div class="field"><label>Раса</label><input id="ch-race" value="'+escapeHtml(c.race)+'"></div>'+
   '<div class="field"><label>Уровень</label><input id="ch-level" type="number" min="1" max="20" value="'+escapeHtml(c.level)+'"></div>'+
   '<div class="field"><label>Текущие HP</label><input id="ch-hp" type="number" min="0" value="'+c.hp+'"></div>'+
   '<div class="field"><label>Максимум HP</label><input id="ch-maxhp" type="number" min="1" value="'+c.max_hp+'"></div>'+
   '<div class="field"><label>Класс защиты</label><input id="ch-ac" type="number" min="1" max="40" value="'+displayValue(c.ac,10)+'"></div>'+
   '<div class="field"><label>Инициатива (бонус)</label><input id="ch-initiative" type="number" min="-20" max="20" value="'+(c.initiative===''||c.initiative==null?'':Number(c.initiative))+'"></div>'+
   '</div><h3 style="margin-top:15px">Характеристики</h3>'+statInputs('ch',scores)+
   '<div class="sheet-save-row"><button class="btn primary" id="save-character">Сохранить лист</button></div>';
  $('save-character').onclick=async()=>{
   const body={name:$('ch-name').value,char_class:$('ch-class').value,level:$('ch-level').value,race:$('ch-race').value,hp:$('ch-hp').value,max_hp:$('ch-maxhp').value,ac:$('ch-ac').value,initiative:$('ch-initiative').value,ability_scores:Object.fromEntries(['STR','DEX','CON','INT','WIS','CHA'].map(k=>[k,$('ch-'+k).value]))};
   try{
    await api('/api/characters/'+c.id,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    status('character-status','Карточка персонажа сохранена в campaign.db.','ok');
    await loadCharacters();await openCharacter({id:c.id});
   }catch(e){status('character-status',e.message,'error');}
  };
 }
}
async function openCharacter(c){
 selectedCharacter=c.id;
 selectedCharacterTab='combat';
 skillFilter='';
 await loadCharacters();
 $('character-editor').innerHTML='<div class="sheet-empty">Загружаю лист персонажа…</div>';
 try{
  const r=await api('/api/characters/'+c.id);
  selectedCharacterData=r.character;
  if(!selectedCharacterData)throw new Error('Пустой ответ карточки персонажа.');
  renderCharacterSheet(selectedCharacterData);
 }catch(e){
  $('character-editor').innerHTML='<div class="sheet-empty">'+escapeHtml(e.message)+'</div>';
  status('character-status',e.message,'error');
 }
}
async function loadAdventures(){
 try{const r=await api('/api/adventures');$('adventure-list').innerHTML='';r.adventures.forEach(a=>{const b=document.createElement('button');b.textContent=a.filename+' · '+a.characters_count+' символов';b.onclick=()=>selectAdventure(a.id);$('adventure-list').appendChild(b);});}
 catch(e){status('adventure-status',e.message,'error');}
}
function showDraft(d){
 currentDraft=d;
 const globalNotes=Array.isArray(d.review_notes)?d.review_notes:[];
 const abilityLabels={STR:'СИЛ',DEX:'ЛОВ',CON:'ТЕЛ',INT:'ИНТ',WIS:'МДР',CHA:'ХАР'};
 const reviewHtml=globalNotes.length?'<h3>Замечания по документу</h3><div class="notice">'+globalNotes.map(x=>'<div>• '+escapeHtml(x)+'</div>').join('')+'</div>':'<div class="notice">Общие замечания не сформированы. Всё равно проверь извлечённые данные.</div>';
 const npcHtml=d.npcs.map((n,i)=>{
  const scores=n.ability_scores||{};
  const stats=Object.keys(abilityLabels).map(k=>abilityLabels[k]+': '+(scores[k]??'не распознано')).join(' · ');
  const notes=Array.isArray(n.review_notes)?n.review_notes:[];
  const sb=n.stat_block||{};
  const tierOpts=['minion','elite','boss'].map(t=>'<option '+(t===(sb.tier||'minion')?'selected':'')+'>'+t+'</option>').join('');
  const attacksJson=JSON.stringify(sb.attacks||[{name:'Атака',damage_dice:'1d6',damage_type:'Slashing',to_hit_bonus:2,range_type:'melee'}],null,1);
  const sbHtml='<div class="small" style="margin-top:6px"><b>Статблок (структурно):</b><div class="row" style="margin-top:4px"><label>Тир <select id="sb-tier-'+i+'">'+tierOpts+'</select></label><label>Архетип <input id="sb-arch-'+i+'" value="'+escapeHtml(sb.archetype||'')+'" placeholder="goblin"></label><label>КД <input id="sb-ac-'+i+'" type="number" min="1" max="30" value="'+escapeHtml(sb.armor_class??'')+'" style="width:70px"></label><label>HP <input id="sb-hp-'+i+'" type="number" min="1" value="'+escapeHtml(sb.hit_points??'')+'" style="width:80px"></label><label>CR <input id="sb-cr-'+i+'" value="'+escapeHtml(sb.challenge_rating||'')+'" style="width:70px"></label></div><label>Атаки (JSON: name, damage_dice, damage_type, to_hit_bonus, range_type)</label><textarea id="sb-attacks-'+i+'" style="min-height:70px">'+escapeHtml(attacksJson)+'</textarea><button class="btn" data-statblock-save="'+i+'">Сохранить статблок</button> <span class="muted" id="sb-result-'+i+'"></span></div>';
  return '<div class="notice"><b>'+escapeHtml(n.name)+'</b> · '+escapeHtml(n.category||'npc')+' · '+escapeHtml(n.disposition||'neutral')+'<div class="small">HP '+escapeHtml(n.hp??'не распознано')+'/'+escapeHtml(n.max_hp??'не распознано')+' · КД '+escapeHtml(n.ac??'не распознана')+' · ур. '+escapeHtml(n.level??'не указан')+'</div><div class="small">'+escapeHtml(stats)+'</div><div class="small muted">'+escapeHtml(n.description||'')+'</div>'+(notes.length?'<div class="small" style="color:#e7bf83">'+notes.map(x=>'⚠ '+escapeHtml(x)).join('<br>')+'</div>':'')+sbHtml+'</div>';
 }).join('');
 $('adventure-preview').innerHTML='<h3>'+escapeHtml(d.name)+'</h3><p>'+escapeHtml(d.summary||'')+'</p><div class="grid"><div class="notice">Локаций: '+d.locations.length+'</div><div class="notice">NPC и врагов: '+d.npcs.length+'</div></div>'+reviewHtml+'<h3>Локации</h3>'+d.locations.map(l=>'<div class="notice"><b>'+escapeHtml(l.name)+'</b><div class="small">'+escapeHtml(l.description||'')+'</div><div class="small muted">'+escapeHtml((l.connections||[]).join(' · '))+'</div></div>').join('')+'<h3>Персонажи и противники</h3>'+npcHtml+'<div class="field"><label>VK peer_id, чтобы сразу подключить кампанию к беседе (необязательно)</label><input id="adventure-peer" type="number" placeholder="Например, ID беседы VK"></div><button class="btn primary" id="import-adventure">Создать кампанию и сохранить в игровой базе</button>';
 $('import-adventure').onclick=importAdventure;
 $('adventure-preview').querySelectorAll('[data-statblock-save]').forEach(btn=>{
  btn.onclick=async()=>{
   const i=btn.dataset.statblockSave;const n=d.npcs[Number(i)];
   let attacks;try{attacks=JSON.parse($('sb-attacks-'+i).value);}catch(e){$('sb-result-'+i).textContent='Атаки: невалидный JSON.';return;}
   const numOrNull=v=>{const t=String(v).trim();return t===''?null:Number(t);};
   const edits={tier:$('sb-tier-'+i).value,archetype:$('sb-arch-'+i).value.trim(),armor_class:numOrNull($('sb-ac-'+i).value),hit_points:numOrNull($('sb-hp-'+i).value),challenge_rating:$('sb-cr-'+i).value.trim()||null,attacks:attacks};
   try{
    await api('/api/adventures/'+selectedAdventure+'/statblock',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({npc_name:n.name,edits:edits})});
    $('sb-result-'+i).textContent='Сохранено.';
    status('adventure-status','Статблок NPC «'+n.name+'» сохранён в черновике.','ok');
   }catch(e){$('sb-result-'+i).textContent=e.message;status('adventure-status',e.message,'error');}
  };
 });
}
async function selectAdventure(id){
 selectedAdventure=id;currentDraft=null;
 try{const a=await api('/api/adventures/'+id);
  if(a.draft){showDraft(a.draft);status('adventure-status','Черновик готов. Перед импортом можно исправить статблоки прямо здесь.','ok');}
  else{$('adventure-preview').innerHTML='<h3>'+escapeHtml(a.filename)+'</h3><div class="muted small">Извлечено символов: '+a.characters_count+'</div><pre>'+escapeHtml(a.preview_text)+'</pre><button class="btn primary" id="parse-adventure">Разобрать приключение выбранной моделью</button>';$('parse-adventure').onclick=parseAdventure;}
 }
 catch(e){status('adventure-status',e.message,'error');}
}
async function parseAdventure(){
 status('adventure-status','Модель анализирует приключение и извлекает структуру. Это может занять время…');
 try{
  const r=await api('/api/adventures/'+selectedAdventure+'/parse',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
  showDraft(r.draft);
  status('adventure-status','Черновик готов. Проверь имена, HP, КД и характеристики; боевые блоки можно исправить прямо в черновике.','ok');
 }catch(e){status('adventure-status',e.message,'error');}
}
async function importAdventure(){
 if(!currentDraft)return;
 if(!confirm('Создать кампанию и импортировать её NPC и локации в базу игрового движка?'))return;
 try{
  const r=await api('/api/adventures/'+selectedAdventure+'/import',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({peer_id:$('adventure-peer').value})});
  const warnings=Array.isArray(r.warnings)?r.warnings:[];
  const summary='Кампания создана: '+r.name+'. Локаций: '+r.locations+'; NPC: '+r.npcs+(r.peer_id?' · привязана к VK peer_id '+r.peer_id:' · не привязана к беседе VK');
  status('adventure-status',summary+(warnings.length?'\n\nТребуют проверки:\n• '+warnings.join('\n• '):'\nПредупреждений при импорте нет. Всё равно проверь статистику.'),warnings.length?'error':'ok');
  loadCampaigns();
 }catch(e){status('adventure-status',e.message,'error');}
}
function createWizard(p, opts){
 const E=id=>document.getElementById(p+'-'+id);
 const is5e=opts.mode==='5e';
 let catalog=null,step=1,raceId='',classId='',sourceFilter=null;
 const STEPS=['Основное','Раса','Класс','Характеристики','Навыки','Снаряжение и заклинания','Проверка'];
 const METHOD_LABELS={point_buy:'Покупка очков',standard:'Стандартный массив',rolled:'Броски 4к6',manual:'Вручную'};
 function shellHTML(){
  return `<div id="${p}-shell" class="builder-shell" style="display:none">
 <aside class="builder-nav" id="${p}-nav"></aside>
 <div class="builder-main">
 <div class="row" style="justify-content:space-between;align-items:center"><h4 id="${p}-step-title" style="margin:0">Основное</h4><span class="muted small" id="${p}-progress-label"></span></div>
 <div class="builder-progress"><div class="builder-progress-fill" id="${p}-progress-fill" style="width:14%"></div></div>
 <div class="field"><label>VK user_id владельца</label><input id="${p}-vk-user" type="number" placeholder="ID игрока в VK"></div>
 <div id="${p}-step-1" class="builder-step">
  <div class="grid"><div class="field"><label>Имя</label><input id="${p}-name" placeholder="Имя героя"></div><div class="field"><label>Мировоззрение</label><select id="${p}-alignment"></select></div></div>
  <div class="field"><label>Стартовый уровень</label><select id="${p}-level"></select><span class="muted small"> Уровень 3+ требует подкласс; уровни 4/8/12/16/19 дают ASI на шаге характеристик.</span></div>
  <div class="field"><label>Предыстория</label><select id="${p}-background"></select></div>
  <div class="field"><label>Биография / пара слов о герое</label><textarea id="${p}-biography" style="min-height:70px"></textarea></div>
 </div>
 <div id="${p}-step-2" class="builder-step" style="display:none">
  <div class="field"><label>Поиск расы</label><input id="${p}-race-search" placeholder="эльф, гном, tiefling…"></div>
  <div id="${p}-sources" class="row" style="margin-bottom:8px"></div>
  <div class="field"><label>Раса</label><div id="${p}-race-grid" class="pick-grid"></div></div>
  <div class="notice small" id="${p}-race-info"></div>
  <div class="field" id="${p}-racial-mode-wrap"><label>Расовые бонусы</label><select id="${p}-racial-mode"><option value="flexible">Гибкие +2/+1 (2024)</option><option value="flexible3">Гибкие +1/+1/+1 (2024)</option><option value="table">По таблице расы (2014)</option></select></div>
  <div class="row" id="${p}-racial-row"></div>
 </div>
 <div id="${p}-step-3" class="builder-step" style="display:none">
  <div class="field"><label>Поиск класса</label><input id="${p}-class-search" placeholder="воин, маг, warlock…"></div>
  <div class="field"><label>Класс</label><div id="${p}-class-grid" class="pick-grid"></div></div>
  <div class="notice small" id="${p}-class-info"></div>
  <div class="field"><label>Подкласс (обязателен на уровне 3+)</label><input id="${p}-subclass" list="${p}-subclass-list" placeholder="например, Чемпион"><datalist id="${p}-subclass-list"></datalist></div>
 </div>
 <div id="${p}-step-4" class="builder-step" style="display:none">
  <select id="${p}-method" style="display:none"></select>
  <div class="method-tabs" id="${p}-method-tabs"></div>
  <div class="row"><button class="btn" id="${p}-roll" type="button">🎲 Бросить характеристики</button><span class="muted small" id="${p}-cost"></span></div>
  <div class="ability-grid" id="${p}-abilities" style="margin-top:10px"></div>
  <div id="${p}-asi-wrap" style="margin-top:10px"><div class="notice small">Повышения характеристик (ASI): каждое повышение на уровнях 4/8/12/16/19 — это +2 очка (например, +2 в одну или +1 в две). Оставь пустыми, если не нужно.</div><div class="row" id="${p}-asi"></div></div>
  <p class="muted small">Расовые бонусы применятся автоматически на следующем шаге расчёта.</p>
 </div>
 <div id="${p}-step-5" class="builder-step" style="display:none">
  <div class="notice small" id="${p}-skills-info"></div>
  <div id="${p}-skills" class="row"></div>
  <div id="${p}-expertise-wrap" style="display:none;margin-top:10px"><div class="notice small">Мастерство плута (до 2 из выбранных):</div><div id="${p}-expertise" class="row"></div></div>
 </div>
 <div id="${p}-step-6" class="builder-step" style="display:none">
  <div class="grid"><div class="field"><label>Доспех</label><select id="${p}-armor"></select></div><div class="field"><label>Оружие</label><select id="${p}-weapon"></select></div></div>
  <div class="row"><label class="row"><input id="${p}-shield" type="checkbox" style="width:auto"> Щит</label><label class="row"><input id="${p}-gold" type="checkbox" style="width:auto"> Вместо снаряжения взять золото (5d4×10)</label></div>
  <div id="${p}-spells-wrap" style="display:none"><div class="field"><label>Заговоры (через запятую, имена из каталога движка)</label><input id="${p}-cantrips" placeholder="Fire Bolt, Light"></div><div class="field"><label>Заклинания 1 уровня</label><input id="${p}-spells" placeholder="Magic Missile, Shield"></div></div>
 </div>
 <div id="${p}-step-7" class="builder-step" style="display:none">
  <pre id="${p}-review"></pre>
  <button class="btn primary" id="${p}-create">Создать персонажа</button>
 </div>
 <div class="row" style="margin-top:12px"><button class="btn" id="${p}-prev">← Назад</button><button class="btn" id="${p}-next">Далее →</button></div>
 </div>
 <aside class="builder-summary" id="${p}-summary"></aside>
</div>`;
 }
 function race(){return catalog?catalog.races.find(r=>r.id===raceId):null;}
 function cls(){return catalog?catalog.classes.find(c=>c.id===classId):null;}
 function modText(v){return (v>=0?'+':'−')+Math.abs(v);}
 function abilityMod(score){return Math.floor((Number(score||10)-10)/2);}
 function specBonuses(){
  if(!catalog)return {};
  const bonuses={};
  try{
   if(is5e){
    const r=race();if(!r)return {};
    if(r.half_elf_choice){bonuses['CHA']=2;const a=E('rplus1a'),b=E('rplus1b');if(a)bonuses[a.value]=1;if(b)bonuses[b.value]=1;}
    else if(r.fixed_bonuses){Object.assign(bonuses,r.ability_bonuses_table||{});}
    else{const a=E('rplus2'),b=E('rplus1');if(a&&b){bonuses[a.value]=2;bonuses[b.value]=1;}}
    return bonuses;
   }
   const mode=E('racial-mode').value;
   if(mode==='flexible'){bonuses[E('rplus2').value]=2;bonuses[E('rplus1').value]=1;}
   else if(mode==='flexible3'){bonuses[E('rplus1a').value]=1;bonuses[E('rplus1b').value]=1;bonuses[E('rplus1c').value]=1;}
   else{const r=race();if(r)Object.assign(bonuses,r.ability_bonuses_table||{});}
  }catch(e){}
  return bonuses;
 }
 function currentScores(withBonuses){
  const scores={};catalog.abilities.forEach(a=>{scores[a.code]=Number(E('ab-'+a.code)?E('ab-'+a.code).value||10:10);});
  if(withBonuses){const b=specBonuses();Object.entries(b).forEach(([k,v])=>{scores[k]=(scores[k]||10)+v;});}
  return scores;
 }
 function previewAc(scores){
  const armor=catalog.armors.find(a=>a.id===E('armor').value)||catalog.armors[0];
  const dex=abilityMod(scores.DEX);let ac;
  if(armor.kind==='unarmored_barbarian')ac=10+dex+abilityMod(scores.CON);
  else if(armor.kind==='unarmored_monk')ac=10+dex+abilityMod(scores.WIS);
  else if(armor.kind==='none')ac=10+dex;
  else if(armor.kind==='heavy')ac=armor.base;
  else ac=armor.base+(armor.dex_max===null?dex:Math.max(0,Math.min(dex,armor.dex_max)));
  if(E('shield').checked)ac+=2;
  return ac;
 }
 function updateSummary(){
  if(!catalog)return;
  const r=race(),c=cls(),bg=catalog.backgrounds.find(b=>b.id===E('background').value);
  const scores=currentScores(true);
  const hitDie=c?Number(String(c.hit_die).split('d')[1]||8):8;
  const hp=Math.max(1,hitDie+abilityMod(scores.CON));
  const name=(E('name').value||'Без имени').trim();
  const abRow=catalog.abilities.map(a=>'<div style="display:flex;justify-content:space-between"><span>'+escapeHtml(a.name)+'</span><b>'+scores[a.code]+' ('+modText(abilityMod(scores[a.code]))+')</b></div>').join('');
  E('summary').innerHTML='<div class="builder-avatar">'+escapeHtml((name[0]||'?').toUpperCase())+'</div>'
   +'<div style="text-align:center;font-weight:800;font-size:17px">'+escapeHtml(name)+'</div>'
   +'<div class="muted small" style="text-align:center;margin-bottom:10px">'+escapeHtml(r?r.name:'—')+' · '+escapeHtml(c?c.name:'—')+(bg?'<br>'+escapeHtml(bg.name):'')+'<br>уровень 1'+(is5e?' · 5e':'')+'</div>'
   +'<div class="row" style="justify-content:space-between;margin-bottom:10px"><span class="pill">❤️ '+hp+' HP</span><span class="pill">🛡️ '+previewAc(scores)+' КД</span><span class="pill">🏃 '+(r?r.speed:30)+'</span></div>'
   +abRow;
 }
 function renderNav(){
  E('nav').innerHTML=STEPS.map((s,i)=>'<button type="button" class="builder-nav-item'+(i+1===step?' active':'')+(i+1<step?' done':'')+'" data-bstep="'+(i+1)+'"><span class="bnum">'+(i+1<step?'✓':(i+1))+'</span>'+escapeHtml(s)+'</button>').join('');
  E('nav').querySelectorAll('[data-bstep]').forEach(b=>b.onclick=()=>showStep(Number(b.dataset.bstep)));
 }
 function renderRacial(){
  const row=E('racial-row');
  const opts=sel=>catalog.abilities.map(a=>'<option '+(a.code===sel?'selected':'')+' value="'+a.code+'">'+a.name+'</option>').join('');
  if(is5e){
   const r=race();
   if(r&&r.half_elf_choice){row.innerHTML='<span class="muted small">Полуэльф: +2 к Харизме автоматически, выбери две характеристики по +1:</span><label class="row">+1 <select id="'+p+'-rplus1a">'+opts('DEX')+'</select></label><label class="row">+1 <select id="'+p+'-rplus1b">'+opts('WIS')+'</select></label>';}
   else if(r&&r.fixed_bonuses){const b=Object.entries(r.ability_bonuses_table||{}).map(([k,v])=>k+' +'+v).join(', ');row.innerHTML='<span class="muted small">Фиксированные бонусы расы (PHB): '+escapeHtml(b||'—')+'</span>';}
   else{row.innerHTML='<span class="muted small">Расширенный источник 5e: гибкие бонусы MPMM/Tasha</span><label class="row">+2 <select id="'+p+'-rplus2">'+opts('STR')+'</select></label><label class="row">+1 <select id="'+p+'-rplus1">'+opts('CON')+'</select></label>';}
   row.querySelectorAll('select').forEach(s=>s.onchange=updateSummary);
   updateSummary();return;
  }
  const mode=E('racial-mode').value;
  if(mode==='table'){row.innerHTML='<span class="muted small">Бонусы возьмутся из таблицы расы в движке (для рас без таблицы сервер попросит гибкие).</span>';updateSummary();return;}
  if(mode==='flexible'){row.innerHTML='<label class="row">+2 <select id="'+p+'-rplus2">'+opts('STR')+'</select></label><label class="row">+1 <select id="'+p+'-rplus1">'+opts('CON')+'</select></label>';}
  else{row.innerHTML='<label class="row">+1 <select id="'+p+'-rplus1a">'+opts('STR')+'</select></label><label class="row">+1 <select id="'+p+'-rplus1b">'+opts('DEX')+'</select></label><label class="row">+1 <select id="'+p+'-rplus1c">'+opts('CON')+'</select></label>';}
  row.querySelectorAll('select').forEach(s=>s.onchange=updateSummary);
  updateSummary();
 }
 function raceInfo(){
  const r=race();if(!r)return;
  const bonus=Object.entries(r.ability_bonuses_table||{}).map(([k,v])=>k+' +'+v).join(', ')||'— (гибкие)';
  E('race-info').textContent=r.name+' · размер '+r.size+' · скорость '+r.speed+' · языки: '+r.languages.join(', ')+' · табличные бонусы: '+bonus+(r.features&&r.features.length?' · черты: '+r.features.join(', '):'');
  if(is5e)renderRacial();else updateSummary();
 }
 function skillsCounter(){
  const c=cls();if(!c)return;
  const chosen=document.querySelectorAll('#'+p+'-skills [data-bskill]:checked').length;
  E('skills-info').textContent='Навыки класса: выбрано '+chosen+' из '+c.skill_choice.choose+' (доступны: '+c.skill_choice.options.join(', ')+'). Навыки предыстории добавятся автоматически.';
 }
 function classInfo(){
  const c=cls();if(!c)return;
  E('class-info').textContent=c.name+' · кость хитов '+c.hit_die+' · спасброски '+c.saving_throws.join(', ')+' · навыки класса: выбрать '+c.skill_choice.choose+(c.spellcasting_ability?' · заклинания от '+c.spellcasting_ability:'')+(c.features.length?' · черты 1 ур.: '+c.features.join(', '):'');
  E('subclass-list').innerHTML=(c.subclasses||[]).map(s=>'<option value="'+escapeHtml(s)+'">').join('');
  E('spells-wrap').style.display=c.spellcasting_ability?'block':'none';
  E('expertise-wrap').style.display=c.name_en==='Rogue'?'block':'none';
  skillsCounter();
  const armor=E('armor');const curA=armor.value;
  const allowed=new Set(['none','light']);if(c.armor.medium)allowed.add('medium');if(c.armor.heavy)allowed.add('heavy');if(c.name_en==='Barbarian')allowed.add('barbarian');if(c.name_en==='Monk')allowed.add('monk');
  armor.innerHTML=catalog.armors.filter(a=>a.groups.some(g=>allowed.has(g))||a.id==='none').map(a=>'<option value="'+a.id+'">'+escapeHtml(a.name)+'</option>').join('');
  if(armor.querySelector('option[value="'+curA+'"]'))armor.value=curA;
  armor.onchange=updateSummary;
  E('shield').disabled=!c.armor.shield;
  const weapon=E('weapon');const curW=weapon.value;
  const martialOk=c.martial_weapons||c.name_en==='Rogue'||c.name_en==='Bard';
  weapon.innerHTML=catalog.weapons.filter(w=>martialOk||!w.category.toLowerCase().includes('martial')).map(w=>'<option value="'+escapeHtml(w.id)+'">'+escapeHtml(w.name)+' ('+escapeHtml(w.damage)+', '+escapeHtml(w.damage_type)+')</option>').join('');
  if(weapon.querySelector('option[value="'+curW+'"]'))weapon.value=curW;
  weapon.onchange=updateSummary;
  updateSummary();
 }
 function updateCost(){
  if(!catalog||E('method').value!=='point_buy'){E('cost').textContent='';return;}
  let cost=0;catalog.abilities.forEach(a=>{const v=Number(E('ab-'+a.code).value||8);cost+=Number(catalog.point_buy_cost[String(v)]||0);});
  E('cost').textContent='Потрачено очков: '+cost+' / '+catalog.point_buy_budget;
 }
 function updateAbilityCards(){
  catalog.abilities.forEach(a=>{
   const input=E('ab-'+a.code);if(!input)return;
   const badge=E('amod-'+a.code);if(badge)badge.textContent=modText(abilityMod(input.value));
  });
  updateCost();updateSummary();
 }
 function spec(){
  const scores={};catalog.abilities.forEach(a=>{scores[a.code]=Number(E('ab-'+a.code).value||10);});
  const checked=sel=>Array.from(document.querySelectorAll('#'+p+'-'+sel+' [data-bskill]:checked, #'+p+'-'+sel+' [data-bexpertise]:checked')).map(x=>x.value);
  const checkedSkills=Array.from(document.querySelectorAll('#'+p+'-skills [data-bskill]:checked')).map(x=>x.value);
  const checkedExpertise=Array.from(document.querySelectorAll('#'+p+'-expertise [data-bexpertise]:checked')).map(x=>x.value);
  const list=id=>E(id).value.split(',').map(s=>s.trim()).filter(Boolean);
  const out={
   name:E('name').value.trim(),alignment:E('alignment').value,background:E('background').value,biography:E('biography').value,
   race:raceId,'class':classId,subclass:E('subclass').value.trim(),
   ability_method:E('method').value,ability_scores:scores,
   racial_bonuses:specBonuses(),
   skills:checkedSkills,expertise:checkedExpertise,
   armor:E('armor').value,shield:E('shield').checked,weapon:E('weapon').value,take_gold:E('gold').checked,
   cantrips:list('cantrips'),spells:list('spells')
  };
  out.level=Number((E('level')||{}).value||1);
  const asi={};
  catalog.abilities.forEach(a=>{const inp=E('asi-'+a.code);const v=inp?Number(inp.value||0):0;if(v>0)asi[a.code]=v;});
  if(Object.keys(asi).length)out.asi=asi;
  if(is5e){out.ruleset='5e';out.racial_bonus_mode='5e';}
  else{out.racial_bonus_mode=E('racial-mode').value==='table'?'table':'flexible';}
  return out;
 }
 function showStep(n){
  step=Math.max(1,Math.min(7,n));
  for(let i=1;i<=7;i++){const el=E('step-'+i);if(el)el.style.display=i===step?'block':'none';}
  E('step-title').textContent=STEPS[step-1];
  E('progress-label').textContent='Шаг '+step+'/7';
  E('progress-fill').style.width=Math.round(step/7*100)+'%';
  E('prev').disabled=step===1;E('next').style.display=step===7?'none':'';
  renderNav();
  if(step===7)E('review').textContent=JSON.stringify(spec(),null,2);
  updateSummary();
 }
 function sourceOk(item){
  if(!catalog.sources||!sourceFilter)return true;
  const src=item.sources||['dndsu'];
  return src.some(s=>sourceFilter.has(s));
 }
 function renderSources(){
  const wrap=E('sources');if(!wrap)return;
  if(!catalog.sources){wrap.style.display='none';return;}
  if(!sourceFilter)sourceFilter=new Set(catalog.sources.map(s=>s.id));
  wrap.innerHTML='<span class="muted small">Источники:</span>'+catalog.sources.map(s=>'<label class="skill-chip"><input type="checkbox" data-source="'+s.id+'"'+(sourceFilter.has(s.id)?' checked':'')+' style="width:auto"> '+escapeHtml(s.label)+'</label>').join('');
  wrap.querySelectorAll('[data-source]').forEach(ch=>ch.onchange=()=>{
   sourceFilter=new Set(Array.from(wrap.querySelectorAll('[data-source]:checked')).map(x=>x.dataset.source));
   renderRaceCards();renderClassCards();
  });
 }
 function renderRaceCards(){
  const q=E('race-search').value.trim().toLowerCase();
  const items=catalog.races.filter(r=>(!q||(r.name+' '+r.name_en).toLowerCase().includes(q))&&sourceOk(r));
  E('race-grid').innerHTML=items.map(r=>'<button type="button" class="pick-card'+(r.id===raceId?' selected':'')+'" data-race="'+r.id+'"><b>'+escapeHtml(r.name)+'</b><span class="sub">'+escapeHtml(r.name_en)+'</span><span class="chips"><span class="chip">'+escapeHtml(r.size)+'</span><span class="chip">скорость '+r.speed+'</span></span></button>').join('')||'<div class="muted small">Ничего не найдено</div>';
  E('race-grid').querySelectorAll('[data-race]').forEach(b=>b.onclick=()=>{raceId=b.dataset.race;renderRaceCards();raceInfo();});
 }
 function renderClassCards(){
  const q=E('class-search').value.trim().toLowerCase();
  const items=catalog.classes.filter(c=>(!q||(c.name+' '+c.name_en).toLowerCase().includes(q))&&sourceOk(c));
  E('class-grid').innerHTML=items.map(c=>'<button type="button" class="pick-card'+(c.id===classId?' selected':'')+'" data-class="'+c.id+'"><b>'+escapeHtml(c.name)+'</b><span class="sub">'+escapeHtml(c.name_en)+'</span><span class="chips"><span class="chip">'+c.hit_die+'</span><span class="chip">спас. '+c.saving_throws.join('/')+'</span></span></button>').join('')||'<div class="muted small">Ничего не найдено</div>';
  E('class-grid').querySelectorAll('[data-class]').forEach(b=>b.onclick=()=>{classId=b.dataset.class;renderClassCards();classInfo();});
 }
 function fillSelect(sel,items,valueOf,textOf){
  sel.innerHTML=items.map(it=>'<option value="'+escapeHtml(valueOf(it))+'">'+escapeHtml(textOf(it))+'</option>').join('');
 }
 async function load(){
  if(catalog)return catalog;
  catalog=await api(is5e?'/api/builder/catalog?ruleset=5e':'/api/builder/catalog');
  fillSelect(E('alignment'),catalog.alignments,x=>x,x=>x);
  E('level').innerHTML=Array.from({length:20},(_,i)=>'<option value="'+(i+1)+'">Уровень '+(i+1)+'</option>').join('');
  E('level').onchange=updateSummary;
  fillSelect(E('background'),catalog.backgrounds,b=>b.id,b=>b.name+' (навыки: '+b.skills_ru.join(', ')+')');
  E('background').onchange=updateSummary;
  raceId='HUMAN';classId='FIGHTER';
  E('race-search').oninput=renderRaceCards;E('class-search').oninput=renderClassCards;
  renderSources();renderRaceCards();renderClassCards();
  if(is5e){E('racial-mode-wrap').style.display='none';renderRacial();}
  else{E('racial-mode').onchange=renderRacial;renderRacial();}
  E('method').innerHTML=catalog.ability_methods.map(m=>'<option value="'+m+'">'+METHOD_LABELS[m]+'</option>').join('');
  E('method-tabs').innerHTML=catalog.ability_methods.map((m,i)=>'<button type="button" class="method-tab'+(i===0?' active':'')+'" data-method="'+m+'">'+METHOD_LABELS[m]+'</button>').join('');
  E('method-tabs').querySelectorAll('.method-tab').forEach(tab=>tab.onclick=()=>{
   E('method-tabs').querySelectorAll('.method-tab').forEach(t=>t.classList.remove('active'));
   tab.classList.add('active');E('method').value=tab.dataset.method;updateCost();
  });
  const defaults={STR:15,DEX:14,CON:13,INT:12,WIS:10,CHA:8};
  E('abilities').innerHTML=catalog.abilities.map(a=>'<div class="ability-card"><div class="aname">'+escapeHtml(a.name)+' · '+a.code+'</div><input id="'+p+'-ab-'+a.code+'" type="number" min="3" max="20" value="'+defaults[a.code]+'"><div class="amod" id="'+p+'-amod-'+a.code+'">+0</div><div class="stepper"><button type="button" data-adj="-1" data-ab="'+a.code+'">−</button><button type="button" data-adj="1" data-ab="'+a.code+'">+</button></div></div>').join('');
  catalog.abilities.forEach(a=>{E('ab-'+a.code).oninput=updateAbilityCards;});
  E('asi').innerHTML=catalog.abilities.map(a=>'<label class="skill-chip">'+escapeHtml(a.name)+' <input id="'+p+'-asi-'+a.code+'" type="number" min="0" max="20" value="0" style="width:52px"> </label>').join('');
  E('abilities').querySelectorAll('[data-adj]').forEach(btn=>btn.onclick=()=>{const inp=E('ab-'+btn.dataset.ab);inp.value=Math.max(3,Math.min(20,Number(inp.value||10)+Number(btn.dataset.adj)));updateAbilityCards();});
  E('skills').innerHTML=catalog.skills.map(s=>'<label class="skill-chip"><input type="checkbox" data-bskill value="'+escapeHtml(s)+'"> '+escapeHtml(s)+'</label>').join('');
  E('expertise').innerHTML=catalog.skills.map(s=>'<label class="skill-chip"><input type="checkbox" data-bexpertise value="'+escapeHtml(s)+'"> '+escapeHtml(s)+'</label>').join('');
  E('skills').onchange=skillsCounter;E('expertise').onchange=updateSummary;
  E('shield').onchange=updateSummary;E('gold').onchange=updateSummary;
  E('name').oninput=updateSummary;
  raceInfo();classInfo();updateAbilityCards();
  return catalog;
 }
 function init(){
  document.getElementById(opts.root).innerHTML=shellHTML();
  renderNav();
  E('prev').onclick=()=>showStep(step-1);
  E('next').onclick=()=>showStep(step+1);
  E('roll').onclick=()=>{
   document.querySelectorAll('#'+p+'-method-tabs .method-tab').forEach(t=>t.classList.toggle('active',t.dataset.method==='rolled'));
   E('method').value='rolled';
   catalog.abilities.forEach(a=>{
    const dice=[0,0,0,0].map(()=>1+Math.floor(Math.random()*6)).sort((x,y)=>x-y);
    E('ab-'+a.code).value=dice[1]+dice[2]+dice[3];
   });
   updateAbilityCards();
  };
  E('create').onclick=async()=>{
   const vkUser=Number(E('vk-user').value);
   if(!vkUser){status(opts.status,'Укажи VK user_id владельца.','error');return;}
   try{
    const r=await api('/api/characters/create',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({vk_user_id:vkUser,ruleset:opts.mode,spec:spec()})});
    E('shell').style.display='none';
    status(opts.status,'Персонаж создан (ID '+r.id+').','ok');
    if(opts.onCreated)opts.onCreated(r.id);
   }catch(e){status(opts.status,e.message,'error');}
  };
  document.getElementById(opts.openBtn).onclick=async()=>{
   const shell=E('shell');shell.style.display=shell.style.display==='none'?'grid':'none';
   if(shell.style.display==='grid'){try{await load();showStep(1);}catch(e){status(opts.status,e.message,'error');}}
  };
 }
 return {init};
}
createWizard('b',{root:'builder-root',mode:'builder',openBtn:'open-builder',status:'create2024-status',onCreated:id=>{document.querySelector('[data-tab="characters"]').click();openCharacter({id});}}).init();
createWizard('c5',{root:'builder5e-root',mode:'5e',openBtn:'open-builder5e',status:'create5e-status',onCreated:id=>{document.querySelector('[data-tab="characters"]').click();openCharacter({id});}}).init();

$('reload-campaigns').onclick=loadCampaigns;$('reload-characters').onclick=loadCharacters;$('reload-adventures').onclick=loadAdventures;
$('generate-adventure').onclick=async()=>{
 status('adventure-status','Собираю приключение «под ключ»…');
 try{
  const r=await api('/api/adventures/generate',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({theme:$('gen-theme').value,party_level:Number($('gen-level').value)||1,party_size:Number($('gen-size').value)||3,use_llm:$('gen-llm').checked})});
  await loadAdventures();await selectAdventure(r.id);
  status('adventure-status','Приключение «'+r.draft.name+'» готово: проверь черновик и нажми «Создать кампанию».','ok');
 }catch(e){status('adventure-status',e.message,'error');}
};
$('upload-adventure').onclick=async()=>{
 const file=$('adventure-file').files[0];if(!file){status('adventure-status','Сначала выбери файл.','error');return;}
 const form=new FormData();form.append('file',file);
 status('adventure-status','Загружаю и извлекаю текст…');
 try{const r=await api('/api/adventures',{method:'POST',body:form});status('adventure-status','Файл загружен, извлечено символов: '+r.characters_count,'ok');$('adventure-file').value='';await loadAdventures();await selectAdventure(r.id);}
 catch(e){status('adventure-status',e.message,'error');}
};
$('import-dice20').onclick=async()=>{
 if(!selectedCharacter){status('character-status','Сначала выбери персонажа, в карточку которого нужно загрузить экспорт.','error');return;}
 const file=$('dice20-file').files[0];
 if(!file){status('character-status','Выбери JSON-файл, экспортированный из Dice20.','error');return;}
 if(!confirm('Импортировать данные из '+file.name+' в карточку выбранного персонажа? Его VK ID и PDF-запись сохранятся, а параметры листа будут обновлены. Текущие HP/золото в запущенных кампаниях будут синхронизированы с экспортом.'))return;
 const form=new FormData();form.append('file',file);
 status('character-status','Проверяю Dice20 JSON и обновляю карточку…');
 try{
  const result=await api('/api/characters/'+selectedCharacter+'/import-dice20',{method:'POST',body:form});
  $('dice20-file').value='';
  status('character-status','Импортировано: '+result.name+' · '+result.class+' · уровень '+result.level+'. Предметов: '+result.inventory_count+', особенностей: '+result.feature_count+', ресурсов: '+result.resources_count+'.','ok');
  await loadCharacters();await openCharacter({id:result.id});
 }catch(e){status('character-status',e.message,'error');}
};
async function loadBestiary(){
 try{
  const q=$('bestiary-search').value.trim();
  const r=await api('/api/bestiary?q='+encodeURIComponent(q));
  $('bestiary-list').innerHTML=r.bestiary.length?r.bestiary.map(m=>'<div class="notice"><b>'+escapeHtml(m.name)+'</b> · CR '+escapeHtml(m.cr||'—')+' · HP '+m.hp+' · КД '+m.ac+'<div class="small muted">'+escapeHtml(m.creature_type||'')+' '+escapeHtml(m.tier)+' · '+m.attacks.map(a=>escapeHtml(a.name)+' '+escapeHtml(a.damage_dice)+' ('+((a.to_hit_bonus>=0?'+':'')+a.to_hit_bonus)+')').join(' · ')+'</div></div>').join(''):'<div class="muted">Ничего не найдено.</div>';
 }catch(e){status('campaign-status',e.message,'error');}
}
$('load-bestiary').onclick=loadBestiary;
$('bestiary-search').addEventListener('keydown',e=>{if(e.key==='Enter')loadBestiary();});

async function loadCampaignOptions(selectId){
  try{const r=await api('/api/campaigns'); const s=$(selectId); if(!s)return; s.innerHTML='';
  r.campaigns.forEach(c=>{const o=document.createElement('option');o.value=c.id;o.textContent=c.name;s.appendChild(o);});}catch(e){}
}
function layoutLocations(locs){
  const byName=new Map(locs.map(l=>[l.name,l])); const layer=new Map(); const q=[];
  if(locs.length){layer.set(locs[0].name,0);q.push(locs[0].name);}
  while(q.length){const n=q.shift(); const l=byName.get(n); if(!l)continue;
    (l.connections||[]).forEach(cn=>{if(byName.has(cn)&&!layer.has(cn)){layer.set(cn,(layer.get(n)||0)+1);q.push(cn);}});}
  locs.forEach(l=>{if(!layer.has(l.name))layer.set(l.name,1);});
  const byLayer={}; locs.forEach(l=>{const k=layer.get(l.name); (byLayer[k]=byLayer[k]||[]).push(l);});
  const pos={};
  Object.entries(byLayer).forEach(([k,arr])=>{const L=Number(k); const radius=L*130;
    arr.forEach((l,i)=>{const a=(2*Math.PI*i)/Math.max(1,arr.length)+L; pos[l.name]=[400+radius*Math.cos(a),300+radius*Math.sin(a)];});});
  if(locs.length)pos[locs[0].name]=[400,300];
  return pos;
}
function showLocationDetail(l,d){
  if(!l)return;
  const npcs=(d.npcs||[]).filter(n=>n.location_name===l.name).map(n=>n.name);
  $('map-detail').innerHTML='<h3>'+escapeHtml(l.name)+'</h3><p>'+escapeHtml(l.description||'—')+'</p>'
    +'<p class="muted small">Связи: '+escapeHtml((l.connections||[]).join(', ')||'—')+'</p>'
    +'<p class="muted small">NPC здесь: '+escapeHtml(npcs.join(', ')||'—')+'</p>';
}
function renderWorldMap(d){
  const locs=d.locations||[]; const pos=layoutLocations(locs);
  const byName=new Map(locs.map(l=>[l.name,l]));
  let edges=''; const seen=new Set();
  locs.forEach(l=>{(l.connections||[]).forEach(cn=>{
    if(!byName.has(cn)||!pos[l.name]||!pos[cn])return;
    const key=[l.name,cn].sort().join('|'); if(seen.has(key))return; seen.add(key);
    edges+='<line x1="'+pos[l.name][0]+'" y1="'+pos[l.name][1]+'" x2="'+pos[cn][0]+'" y2="'+pos[cn][1]+'" stroke="#3a4658" stroke-width="2"/>';
  });});
  let nodes='';
  locs.forEach(l=>{const xy=pos[l.name]; if(!xy)return; const isCurrent=l.name===d.current_location;
    nodes+='<g data-loc="'+escapeHtml(l.name)+'" style="cursor:pointer"><circle cx="'+xy[0]+'" cy="'+xy[1]+'" r="16" fill="'+(isCurrent?'#87683c':'#202733')+'" stroke="#d9a85d" stroke-width="2"/><text x="'+xy[0]+'" y="'+(xy[1]+36)+'" fill="#edf1f7" font-size="12" text-anchor="middle">'+escapeHtml(l.name.slice(0,24))+'</text></g>';});
  $('world-map').innerHTML=locs.length?'<svg viewBox="0 0 800 600" style="width:100%;background:#11161e;border:1px solid #303a49;border-radius:12px">'+edges+nodes+'</svg>':'<p class="muted">В кампании нет локаций.</p>';
  document.querySelectorAll('#world-map g[data-loc]').forEach(g=>g.addEventListener('click',()=>showLocationDetail(byName.get(g.dataset.loc),d)));
  status('map-status','Локаций: '+locs.length+' · Текущая: '+(d.current_location||'—'),'ok');
  if(locs.length)showLocationDetail(byName.get(d.current_location)||locs[0],d);
}
async function loadWorldMap(){
  const id=$('map-campaign').value; if(!id)return;
  try{const d=await api('/api/campaigns/'+encodeURIComponent(id)); renderWorldMap(d);}
  catch(e){status('map-status',e.message,'error');}
}
async function loadPlayerOptions(){
  try{const r=await api('/api/characters'); const s=$('player-character'); if(!s)return; s.innerHTML='';
  r.characters.forEach(c=>{const o=document.createElement('option');o.value=c.id;o.textContent=c.name+' · уровень '+(c.level||'?');s.appendChild(o);});}catch(e){}
}
async function loadPlayerCabinet(){
  const id=$('player-character').value; if(!id)return;
  try{
    const r=await api('/api/player/cabinet?character_id='+encodeURIComponent(id)); const c=r.character;
    $('player-summary').innerHTML='<h3>'+escapeHtml(c.name)+'</h3>'
      +'<p>'+escapeHtml(c.race||'')+' · '+escapeHtml(c.char_class||'')+(c.subclass?' ('+escapeHtml(c.subclass)+')':'')+' · уровень '+(c.level||'?')+'</p>'
      +'<p>ХП: <b>'+c.hp+'/'+c.max_hp+'</b>'+(c.temp_hp?' · Временные ХП: '+c.temp_hp:'')+' · КЗ: '+(c.ac??'—')+'</p>'
      +'<p class="muted small">Опыт: '+(c.experience??'—')+' · Инициатива: '+(c.initiative||'—')+' · Скорость: '+(c.speed||'—')+'</p>';
    const q=r.quests||[];
    $('player-quests').innerHTML='<h4>Активные задания</h4>'+(q.length?q.map(x=>'<div>🧭 ['+x.id+'] '+escapeHtml(x.title)+(x.giver_name?' — от '+escapeHtml(x.giver_name):'')+'</div>').join(''):'<p class="muted">Нет активных заданий.</p>');
    const j=r.journal||[];
    $('player-journal').innerHTML='<h4>Журнал</h4>'+(j.length?j.map(x=>'<div><b>'+escapeHtml(x.category)+':</b> '+escapeHtml(x.fact)+'</div>').join(''):'<p class="muted">Журнал пуст.</p>');
    status('player-status','Кабинет игрока загружен.','ok');
  }catch(e){status('player-status',e.message,'error');}
}
async function rollCabinetDice(expr,outId){
  const out=$(outId);
  try{const r=await api('/api/dice/roll?expr='+encodeURIComponent(expr));
    out.textContent=expr+': '+r.rolls.join(' + ')+(r.modifier?' ('+(r.modifier>0?'+':'')+r.modifier+')':'')+' = '+r.total;
  }catch(e){out.textContent=e.message;}
}
async function loadGmCombat(){
  const id=$('gm-campaign').value; if(!id)return;
  try{
    const r=await api('/api/campaigns/'+encodeURIComponent(id)+'/combat');
    if(!r.combatants||!r.combatants.length){$('gm-combat').innerHTML='<p class="muted">Бой не идёт (или не сохранён).</p>';$('gm-grid').textContent='';status('gm-status','Боя нет.','ok');return;}
    const rows=r.combatants.map(c=>'<div>'+escapeHtml(c.name)+' ('+escapeHtml(c.side)+') — ХП '+c.hp+'/'+c.max_hp+', КЗ '+c.ac+', инициатива '+c.initiative+(c.zone?' · зона '+escapeHtml(c.zone):'')+(c.grid_x!==null&&c.grid_x!==undefined?' · клетка ['+c.grid_x+','+c.grid_y+']':'')+(c.conditions&&c.conditions.length?' · '+escapeHtml(c.conditions.join(', ')):'')+'</div>').join('');
    $('gm-combat').innerHTML='<p>Раунд '+r.round+' · Ход: <b>'+escapeHtml(r.current||'—')+'</b></p>'+rows;
    const withGrid=r.combatants.filter(c=>c.grid_x!==null&&c.grid_x!==undefined);
    if(withGrid.length){
      const xs=withGrid.map(c=>c.grid_x), ys=withGrid.map(c=>c.grid_y);
      const lines=[];
      for(let y=Math.max(...ys);y>=Math.min(...ys);y--){
        let row='';
        for(let x=Math.min(...xs);x<=Math.max(...xs);x++){
          const who=withGrid.find(c=>c.grid_x===x&&c.grid_y===y);
          row+=who?(who.side==='Player'?'P. ':'E. '):'. ';
        }
        lines.push(row.trimEnd());
      }
      $('gm-grid').textContent='Сетка боя (P — игрок, E — враг):\n'+lines.join('\n');
    }else{$('gm-grid').textContent='';}
    status('gm-status','Бой загружен (просмотр сохранённого состояния).','ok');
  }catch(e){status('gm-status',e.message,'error');}
}
async function rollGmDice(){
  const expr=$('gm-dice-expr').value||'2d6';
  try{const r=await api('/api/dice/roll?expr='+encodeURIComponent(expr));
    $('gm-dice-result').textContent=expr+': '+r.rolls.join(' + ')+(r.modifier?' ('+(r.modifier>0?'+':'')+r.modifier+')':'')+' = '+r.total;
  }catch(e){$('gm-dice-result').textContent=e.message;}
}
if($('load-map'))$('load-map').onclick=loadWorldMap;
if($('load-player'))$('load-player').onclick=loadPlayerCabinet;
if($('load-gm-combat'))$('load-gm-combat').onclick=loadGmCombat;
if($('gm-roll-dice'))$('gm-roll-dice').onclick=rollGmDice;
loadCampaignOptions('map-campaign');loadCampaignOptions('gm-campaign');loadPlayerOptions();

loadConfig();loadCampaigns();loadCharacters();loadAdventures();
</script>
</body></html>"""


def _json_bytes(payload: object) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _int_value(value: object, label: str, minimum: int, maximum: int) -> int:
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}: нужно целое число.") from exc
    if not minimum <= result <= maximum:
        raise ValueError(f"{label}: допустимый диапазон {minimum}–{maximum}.")
    return result


def _safe_json(raw: str | None, fallback: object) -> object:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return fallback


def _campaign_recaps(campaign_id: str, limit: int = 3) -> list[dict[str, Any]]:
    try:
        from app import recap as recap_module

        recap_module.init_recaps()
        return recap_module.list_recaps(str(campaign_id), limit=limit)
    except Exception:
        return []


def _campaign_snapshots_count(campaign_id: str) -> int:
    try:
        from app import snapshots as snapshots_module

        snapshots_module.init_snapshots()
        return snapshots_module.count_snapshots_for_campaign(str(campaign_id))
    except Exception:
        return 0


def _campaign_character_reputation(
    vk_user_id: int, character_id: int, peer_id: int | None
) -> dict[str, Any] | None:
    """Best-effort reputation summary for the campaign card (Stage 5)."""
    try:
        from app.relationships import get_reputation, init_relationships

        init_relationships()
        return get_reputation(vk_user_id, character_id, peer_id=peer_id)
    except Exception:
        return None


def _realmai_db_exists() -> bool:
    from db.database import DB_PATH
    return DB_PATH.exists()


def roll_dice_expression(expression: str) -> dict[str, Any]:
    """Roll a dice expression (e.g. ``2d6+3``) server-side for GM/player tools."""
    expr = str(expression or "").strip()[:50]
    if not expr:
        raise ValueError("Укажи выражение кости, например 2d6+3.")
    result = _roll_dice_expression(expr)
    return {
        "expression": result.expression,
        "rolls": result.rolls,
        "modifier": result.modifier,
        "total": result.total,
    }


def campaign_combat_summary(campaign_id: str) -> dict[str, Any] | None:
    """Read-only view of a saved combat (does not touch the live VK session)."""
    if not _realmai_db_exists():
        return None
    factory = get_session_factory(get_engine())
    with factory() as db:
        campaign = db.get(CampaignRow, str(campaign_id))
        if campaign is None:
            return None
        raw = campaign.combat_state_json
    if not raw:
        return {"active": False, "round": 0, "current": None, "combatants": []}
    try:
        state = CombatState.model_validate_json(raw)
    except Exception:
        return {"active": False, "error": "Повреждённый JSON боя.", "combatants": []}
    current = None
    if state.combatants and 0 <= state.current_turn_index < len(state.combatants):
        current = state.combatants[state.current_turn_index].name
    return {
        "active": bool(state.is_active),
        "round": int(state.round_number),
        "current": current,
        "combatants": [
            {
                "name": c.name,
                "side": c.side.value,
                "hp": c.character.hp,
                "max_hp": c.character.max_hp,
                "ac": c.character.ac,
                "initiative": c.initiative,
                "is_alive": bool(c.is_alive),
                "zone": c.current_zone,
                "grid_x": c.grid_x,
                "grid_y": c.grid_y,
                "conditions": [str(cond.condition_type.value) for cond in c.conditions],
            }
            for c in state.combatants
        ],
    }


def player_cabinet(character_id: int) -> dict[str, Any] | None:
    """Player-cabinet payload: sheet summary + active quests + journal."""
    detail = get_player_character_detail(int(character_id))
    if detail is None:
        return None
    from app.campaign_memory import (
        current_campaign_id,
        list_journal_entries,
        list_quests,
    )

    quests: list[dict[str, Any]] = []
    journal: list[dict[str, Any]] = []
    vk_user_id = detail.get("vk_user_id")
    if vk_user_id is not None:
        campaign_id = current_campaign_id(int(vk_user_id))
        if campaign_id:
            quests = list_quests(campaign_id, status="active")
        journal = list_journal_entries(int(vk_user_id), limit=20)
    return {"character": detail, "quests": quests, "journal": journal}


def list_campaigns() -> list[dict[str, Any]]:
    if not _realmai_db_exists():
        return []
    factory = get_session_factory(get_engine())
    with factory() as db:
        campaigns = db.query(CampaignRow).order_by(CampaignRow.created_at.desc()).all()
        with sqlite3.connect(characters.DB_PATH) as vk_db:
            vk_db.execute(
                """CREATE TABLE IF NOT EXISTS realm_vk_campaigns (
                    peer_id INTEGER PRIMARY KEY,
                    campaign_id TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )"""
            )
            bindings = {
                str(campaign_id): int(peer_id)
                for peer_id, campaign_id in vk_db.execute(
                    "SELECT peer_id, campaign_id FROM realm_vk_campaigns"
                ).fetchall()
            }
        result = []
        for campaign in campaigns:
            result.append({
                "id": campaign.id,
                "name": campaign.name,
                "current_location": campaign.current_location,
                "npc_count": db.query(NPCRow).filter_by(campaign_id=campaign.id).count(),
                "location_count": db.query(LocationRow).filter_by(campaign_id=campaign.id).count(),
                "vk_peer_id": bindings.get(str(campaign.id)),
                "status": getattr(campaign, "status", "active"),
            })
        return result


def list_bestiary(query: str = "") -> list[dict[str, Any]]:
    """List library NPC/monster archetypes for the GM bestiary browser."""
    from bot.scene_hydration import _stats_from_stat_block
    from engine.npc_library import ARCHETYPE_BUILDERS, get_archetype

    needle = str(query or "").strip().casefold()
    result: list[dict[str, Any]] = []
    for key in sorted(ARCHETYPE_BUILDERS):
        block = get_archetype(key)
        label = key.replace("_", " ").title()
        haystack = " ".join(
            [key, label, block.creature_type or "", block.challenge_rating or ""]
        ).casefold()
        if needle and needle not in haystack:
            continue
        hp, _max_hp, ac, _scores = _stats_from_stat_block(block)
        result.append({
            "id": key,
            "name": label,
            "tier": block.tier.value,
            "cr": block.challenge_rating,
            "hp": hp,
            "ac": ac,
            "creature_type": block.creature_type,
            "size": block.size,
            "speed_ft": block.speed_ft,
            "source": block.source,
            "attacks": [
                {
                    "name": attack.name,
                    "damage_dice": attack.damage_dice,
                    "damage_type": str(getattr(attack.damage_type, "value", attack.damage_type)),
                    "to_hit_bonus": attack.to_hit_bonus,
                    "range_type": attack.range_type,
                }
                for attack in block.attacks
            ],
        })
    return result


# --- Free-model picker -------------------------------------------------------
# The admin panel offers a shortcut for choosing a free model. The curated
# list comes from the user's OpenCode config (the same models OpenCode shows
# as «бесплатная»), merged with the live provider catalog so nothing is
# missing when the config is absent or stale.

OPENCODE_CONFIG_CANDIDATES = (
    Path.home() / ".config" / "opencode" / "opencode.json",
    Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))
    / "opencode"
    / "opencode.json",
)

_NON_CHAT_MODEL_TOKENS = (
    "embed", "lyria", "image", "video", "transcribe", "tts", "rerank",
    "moderation",
)

# Free models listed on https://opencode.ai/docs/zen/. The public /models
# endpoint sometimes omits the stealth ones (tidepool/tinsel), but they are
# selectable in OpenCode's own picker, so keep them as a fallback.
OPENCODE_FREE_MODELS = (
    ("big-pickle", "Big Pickle"),
    ("deepseek-v4.1-flash-free", "DeepSeek V4.1 Flash Free"),
    ("flint-40b-free", "Flint 40B Free"),
    ("hy4-flash-free", "Hy4 flash Free"),
    ("iceman-free", "Iceman Free"),
    ("mimo-v2.6-flash-free", "MiMo-V2.6-Flash Free"),
    ("muse-ember-1.1-free", "Muse Ember 1.1 Free"),
    ("nemotron-3.5-lightning-free", "Nemotron 3.5 Lightning Free"),
    ("nemotron-3.5-super-vl-free", "Nemotron 3.5 Super VL Free"),
    ("seaglass-alpha-free", "Seaglass Alpha Free"),
    ("subq-savant-1.4-free", "SubQ Savant 1.4 Free"),
    ("tidepool-alpha-free", "Tidepool Alpha Free"),
    ("tinsel-alpha-free", "Tinsel Alpha Free"),
)


def _opencode_free_extras() -> list[dict[str, Any]]:
    return [
        {
            "id": model_id,
            "label": label,
            "owned_by": "opencode",
            "free": True,
            "chat": True,
        }
        for model_id, label in OPENCODE_FREE_MODELS
    ]


def _merge_models(
    models: list[dict[str, Any]], extras: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    known = {str(model.get("id") or "") for model in models}
    merged = list(models)
    for extra in extras:
        if str(extra.get("id") or "") not in known:
            merged.append(dict(extra))
            known.add(str(extra.get("id") or ""))
    return merged


def _model_is_free(item: dict[str, Any]) -> bool:
    """True for zero-priced chat models, in either catalog shape.

    VEGA/OpenRouter expose ``pricing.prompt``/``completion``; OpenCode Zen
    nests prices under ``pricing.text.input.price``/``output.price``.
    """
    pricing = item.get("pricing") or {}
    if isinstance(pricing, dict):
        prompt = pricing.get("prompt")
        completion = pricing.get("completion")
        if prompt is not None and completion is not None:
            try:
                if float(prompt) == 0 and float(completion) == 0:
                    return True
            except (TypeError, ValueError):
                pass
        text = pricing.get("text")
        if isinstance(text, dict):
            try:
                input_price = float((text.get("input") or {}).get("price"))
                output_price = float((text.get("output") or {}).get("price"))
                if input_price == 0 and output_price == 0:
                    return True
            except (TypeError, ValueError):
                pass
    cost = item.get("cost") or {}
    if isinstance(cost, dict):
        # models.dev / OpenCode Console: {"input": 0, "output": 0}.
        input_cost = cost.get("input")
        output_cost = cost.get("output")
        if input_cost is not None and output_cost is not None:
            try:
                if float(input_cost) == 0 and float(output_cost) == 0:
                    return True
            except (TypeError, ValueError):
                pass
        # OpenCode Zen /models: {"text": {"input": {"price": 0}, ...}}.
        text_cost = cost.get("text")
        if isinstance(text_cost, dict):
            try:
                input_price = float((text_cost.get("input") or {}).get("price"))
                output_price = float((text_cost.get("output") or {}).get("price"))
                if input_price == 0 and output_price == 0:
                    return True
            except (TypeError, ValueError):
                pass
    model_id = str(item.get("id") or "").lower()
    name = str(item.get("name") or "").lower()
    return (
        model_id.endswith(":free")
        or model_id.endswith("-free")
        or "бесплатн" in name
        or "(free)" in name
        or " free" in name
    )


def _model_is_chat(item: dict[str, Any]) -> bool:
    """Reject embeddings/media endpoints that cannot answer a game turn."""
    model_type = str(item.get("type") or "").strip().lower()
    if model_type:
        return model_type == "chat"
    architecture = item.get("architecture") or {}
    outputs = architecture.get("output_modalities")
    if outputs and list(outputs) != ["text"]:
        return False
    model_id = str(item.get("id") or "").lower()
    return not any(token in model_id for token in _NON_CHAT_MODEL_TOKENS)


def _entry_is_free(model_id: str, name: str) -> bool:
    model_id = model_id.lower()
    name = name.lower()
    return (
        model_id.endswith(":free")
        or model_id.endswith("-free")
        or "бесплатн" in name
        or "(free)" in name
    )


def _opencode_config_path() -> Path | None:
    seen: set[Path] = set()
    for candidate in OPENCODE_CONFIG_CANDIDATES:
        try:
            resolved = candidate.resolve()
        except OSError:
            resolved = candidate
        if resolved in seen:
            continue
        seen.add(resolved)
        if candidate.is_file():
            return candidate
    return None


def opencode_free_models() -> list[dict[str, Any]]:
    """Free chat models curated in the local OpenCode config, or [].

    The config is optional: a missing or malformed file simply falls back to
    the live provider catalog, so the panel never breaks because of it.
    """
    path = _opencode_config_path()
    if path is None:
        return []
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    providers = config.get("providers") or config.get("provider") or {}
    if not isinstance(providers, dict):
        return []

    found: list[dict[str, Any]] = []
    for provider_key, provider_cfg in providers.items():
        key = str(provider_key or "").strip().lower()
        if key not in PROVIDER_DEFAULTS or not isinstance(provider_cfg, dict):
            continue
        settings = provider_cfg.get("settings") or provider_cfg.get("options") or {}
        base_url = str(
            settings.get("baseURL")
            or settings.get("baseUrl")
            or provider_cfg.get("baseURL")
            or PROVIDER_DEFAULTS[key]["base_url"]
        ).strip().rstrip("/")
        models = provider_cfg.get("models") or {}
        if isinstance(models, list):
            entries = [
                (str(model.get("modelID") or model.get("id") or ""), model)
                for model in models
                if isinstance(model, dict)
            ]
        elif isinstance(models, dict):
            entries = [
                (str(value.get("modelID") or value.get("id") or slug), value)
                for slug, value in models.items()
                if isinstance(value, dict)
            ]
        else:
            continue
        for model_id, entry in entries:
            if not model_id or entry.get("disabled"):
                continue
            name = str(entry.get("name") or model_id)
            if not _entry_is_free(model_id, name):
                continue
            capabilities = entry.get("capabilities") or {}
            if capabilities.get("tools") is False:
                continue
            found.append({
                "id": model_id,
                "label": name,
                "provider": key,
                "base_url": base_url,
                "source": "opencode",
            })
    return found


def _fetch_provider_models(
    provider: str, base_url: str, api_key: str = "",
) -> list[dict[str, Any]]:
    """Normalized model catalog for one provider (raises on transport errors)."""
    headers = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    endpoint = f"{base_url}/api/tags" if provider == "ollama" else f"{base_url}/models"
    response = httpx.get(endpoint, headers=headers, timeout=20.0, trust_env=False)
    response.raise_for_status()
    payload = response.json()
    models: list[dict[str, Any]] = []
    if provider == "ollama":
        values = payload.get("models", []) if isinstance(payload, dict) else []
        for item in values:
            if not isinstance(item, dict) or not item.get("name"):
                continue
            models.append({
                "id": str(item["name"]),
                "label": str(item["name"]),
                "free": False,
                "chat": True,
            })
        return models
    values = payload.get("data", []) if isinstance(payload, dict) else []
    for item in values:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        model_id = str(item["id"])
        models.append({
            "id": model_id,
            "label": str(item.get("name") or model_id),
            "owned_by": item.get("owned_by"),
            "free": _model_is_free(item),
            "chat": _model_is_chat(item),
            "context": item.get("context_length")
            or (item.get("limit") or {}).get("context"),
        })
    return models


def provider_health() -> dict[str, Any]:
    """Lightweight provider/DB health check for the admin panel (no secrets)."""
    settings = load_provider_settings()
    provider = settings["provider"]
    base_url = settings["base_url"]
    if provider == "ollama":
        endpoint = f"{base_url}/api/tags" if base_url else ""
    else:
        endpoint = f"{base_url}/models" if base_url else ""
    reachable = False
    detail = "не задан адрес API"
    if endpoint:
        try:
            response = httpx.get(endpoint, timeout=3.0, trust_env=False)
            reachable = response.status_code < 500
            detail = f"HTTP {response.status_code}"
        except Exception as exc:  # panel health must never raise
            detail = type(exc).__name__
    return {
        "provider": provider,
        "model": settings["model"],
        "base_url": base_url,
        "reachable": reachable,
        "detail": detail,
        "campaign_db": Path(characters.DB_PATH).exists(),
        "realmai_db": _realmai_db_exists(),
        "ai_metrics": get_ai_metrics(),
    }


def _campaign_facts(campaign_id: str, limit: int = 20) -> list[dict[str, Any]]:
    """Recent journal facts for one campaign from the VK database (read-only)."""
    path = Path(characters.DB_PATH)
    if not path.exists():
        return []
    try:
        with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
            tables = {
                row[0] for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if "campaign_world_facts" not in tables:
                return []
            rows = db.execute(
                """SELECT id, category, fact, created_at FROM campaign_world_facts
                   WHERE campaign_id = ? ORDER BY id DESC LIMIT ?""",
                (str(campaign_id), int(limit)),
            ).fetchall()
    except sqlite3.Error:
        return []
    return [
        {"id": row[0], "category": row[1], "fact": row[2], "created_at": row[3]}
        for row in rows
    ]


def get_campaign_detail(campaign_id: str) -> dict[str, Any] | None:
    if not _realmai_db_exists():
        return None
    factory = get_session_factory(get_engine())
    with factory() as db:
        campaign = db.get(CampaignRow, campaign_id)
        if campaign is None:
            return None
        npcs = db.query(NPCRow).filter_by(campaign_id=campaign_id).order_by(NPCRow.name).all()
        locations = db.query(LocationRow).filter_by(campaign_id=campaign_id).order_by(LocationRow.name).all()
        summaries = (
            db.query(SummaryRow)
            .filter_by(campaign_id=campaign_id)
            .order_by(SummaryRow.end_interaction.desc())
            .limit(3)
            .all()
        )
        with sqlite3.connect(characters.DB_PATH) as vk_db:
            vk_db.execute(
                """CREATE TABLE IF NOT EXISTS realm_vk_campaigns (
                    peer_id INTEGER PRIMARY KEY,
                    campaign_id TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )"""
            )
            binding = vk_db.execute(
                "SELECT peer_id FROM realm_vk_campaigns WHERE campaign_id = ?",
                (str(campaign_id),),
            ).fetchone()
        campaign_characters = []
        available_characters = list_player_characters()
        assignment_rows = []
        with sqlite3.connect(characters.DB_PATH) as vk_db:
            tables = {
                row[0] for row in vk_db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if {"campaign_active_characters", "characters"} <= tables:
                if "campaign_character_states" in tables:
                    assignment_rows = vk_db.execute(
                        """SELECT a.vk_user_id, a.character_id, c.name, c.data,
                                  s.state_json
                           FROM campaign_active_characters a
                           JOIN characters c ON c.id = a.character_id
                             AND c.vk_user_id = a.vk_user_id AND c.active = 1
                           LEFT JOIN campaign_character_states s
                             ON s.campaign_id = a.campaign_id
                            AND s.character_id = a.character_id
                           WHERE a.campaign_id = ?
                           ORDER BY c.name""",
                        (str(campaign_id),),
                    ).fetchall()
                else:
                    assignment_rows = vk_db.execute(
                        """SELECT a.vk_user_id, a.character_id, c.name, c.data, NULL
                           FROM campaign_active_characters a
                           JOIN characters c ON c.id = a.character_id
                             AND c.vk_user_id = a.vk_user_id AND c.active = 1
                           WHERE a.campaign_id = ? ORDER BY c.name""",
                        (str(campaign_id),),
                    ).fetchall()
        for owner_id, character_id, character_name, raw_data, raw_state in assignment_rows:
            data = _safe_json(raw_data, {})
            state = _safe_json(raw_state, data.get("game_state", {}))
            campaign_characters.append({
                "character_id": int(character_id),
                "vk_user_id": int(owner_id),
                "name": character_name,
                "hp": state.get("current_hp", data.get("hp", 0)),
                "max_hp": state.get("max_hp", data.get("max_hp", 0)),
                "ac": state.get("armor_class", data.get("armor_class")),
                "level": state.get("level", data.get("level")),
                "experience": state.get("experience", data.get("experience")),
                "gold": state.get("gold"),
                "levelup_pending_count": len(_pending_levelup(int(character_id), backfill=False)),
                "reputation": _campaign_character_reputation(
                    int(owner_id), int(character_id),
                    int(binding[0]) if binding else None,
                ),
            })
        return {
            "id": campaign.id,
            "name": campaign.name,
            "status": getattr(campaign, "status", "active"),
            "current_location": campaign.current_location,
            "vk_peer_id": int(binding[0]) if binding else None,
            "characters": campaign_characters,
            "available_characters": available_characters,
            "npcs": [{
                "id": npc.id,
                "name": npc.name,
                "race": npc.race,
                "char_class": npc.char_class or "",
                "level": npc.level,
                "ability_scores": npc.ability_scores or {},
                "hp": npc.hp,
                "max_hp": npc.max_hp,
                "ac": npc.ac,
                "disposition": npc.disposition,
                "is_alive": bool(npc.is_alive),
                "description": npc.description or "",
                "personality": npc.personality or "",
                "goal": getattr(npc, "goal", "") or "",
                "location_name": npc.location_name or "",
                "has_stat_block": bool(npc.stat_block_json),
                "stat_block": _safe_json(getattr(npc, "stat_block_json", None), None),
            } for npc in npcs],
            "locations": [{
                "name": location.name,
                "description": location.description or "",
                "connections": location.connections or [],
                "npcs_present": location.npcs_present or [],
            } for location in locations],
            "summaries": [{
                "text": summary.summary_text,
                "start_interaction": summary.start_interaction,
                "end_interaction": summary.end_interaction,
                "created_at": str(summary.created_at),
            } for summary in summaries],
            "facts": _campaign_facts(campaign_id),
            "recaps": _campaign_recaps(campaign_id),
            "snapshots_count": _campaign_snapshots_count(campaign_id),
            "factions": _campaign_factions(campaign_id),
        }


def create_campaign(name: object) -> dict[str, Any]:
    """Create an empty active campaign without changing any existing save."""
    campaign_name = str(name or "").strip()
    if not campaign_name or len(campaign_name) > 100:
        raise ValueError("Название кампании должно содержать от 1 до 100 символов.")
    if not _realmai_db_exists():
        raise ValueError("База RealmAI ещё не создана.")
    campaign = Campaign(name=campaign_name)
    factory = get_session_factory(get_engine())
    with factory() as db:
        db.add(CampaignRow(
            id=campaign.id,
            name=campaign.name,
            created_at=campaign.created_at,
            player_names=[],
            current_location=None,
            interaction_count=0,
            combat_state_json=None,
            status="active",
        ))
        db.commit()
    return get_campaign_detail(campaign.id) or {"id": campaign.id, "name": campaign.name}


def rename_campaign(campaign_id: str, name: object) -> None:
    campaign_name = str(name or "").strip()
    if not campaign_name or len(campaign_name) > 100:
        raise ValueError("Название кампании должно содержать от 1 до 100 символов.")
    factory = get_session_factory(get_engine())
    with factory() as db:
        campaign = db.get(CampaignRow, str(campaign_id))
        if campaign is None:
            raise ValueError("Кампания не найдена.")
        if getattr(campaign, "status", "active") == "archived":
            raise ValueError("Архивную кампанию нельзя переименовать. Сначала восстанови её.")
        campaign.name = campaign_name
        db.commit()


def archive_campaign(campaign_id: str) -> dict[str, Any]:
    """Soft archive a campaign and safely detach its VK peer."""
    factory = get_session_factory(get_engine())
    with factory() as db:
        campaign = db.get(CampaignRow, str(campaign_id))
        if campaign is None:
            raise ValueError("Кампания не найдена.")
        if getattr(campaign, "status", "active") == "archived":
            return {"ok": True, "already_archived": True, "peer_id": None}
        campaign.status = "archived"
        campaign.archived_at = datetime.now()
        db.commit()

    peer_id = None
    with sqlite3.connect(characters.DB_PATH) as vk_db:
        binding = vk_db.execute(
            "SELECT peer_id FROM realm_vk_campaigns WHERE campaign_id = ?",
            (str(campaign_id),),
        ).fetchone() if vk_db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='realm_vk_campaigns'"
        ).fetchone() else None
        if binding:
            peer_id = int(binding[0])
            from app.campaign_memory import migrate_peer_memory
            migrate_peer_memory(peer_id, str(campaign_id), str(characters.DB_PATH))
            vk_db.execute(
                "DELETE FROM realm_vk_campaigns WHERE campaign_id = ?",
                (str(campaign_id),),
            )

    if peer_id is not None:
        from app import realm_service
        running_service = getattr(realm_service, "_service", None)
        if running_service is not None:
            running_service.invalidate_peer_session(peer_id)
    return {"ok": True, "already_archived": False, "peer_id": peer_id}


def assign_character_to_campaign(campaign_id: str, character_id: object) -> dict[str, Any]:
    """Select a player's imported character for this campaign."""
    character_id = _int_value(character_id, "ID персонажа", 1, 2_147_483_647)
    factory = get_session_factory(get_engine())
    with factory() as db:
        campaign = db.get(CampaignRow, str(campaign_id))
        if campaign is None:
            raise ValueError("Кампания не найдена.")
        if getattr(campaign, "status", "active") == "archived":
            raise ValueError("Нельзя назначить персонажа в архивную кампанию.")

    with sqlite3.connect(characters.DB_PATH) as vk_db:
        row = vk_db.execute(
            """SELECT vk_user_id, data FROM characters
               WHERE id = ? AND active = 1""",
            (character_id,),
        ).fetchone()
        if row is None:
            raise ValueError("Активный персонаж не найден.")
        owner_id = int(row[0])
        data = _safe_json(row[1], {})
        characters._get_campaign_character_state_db(
            vk_db, str(campaign_id), owner_id, character_id, data
        )
        vk_db.execute(
            "DELETE FROM campaign_character_exclusions WHERE campaign_id = ? AND vk_user_id = ?",
            (str(campaign_id), owner_id),
        )
        vk_db.execute(
            """INSERT INTO campaign_active_characters
               (campaign_id, vk_user_id, character_id)
               VALUES (?, ?, ?)
               ON CONFLICT(campaign_id, vk_user_id) DO UPDATE SET
                 character_id=excluded.character_id,
                 updated_at=CURRENT_TIMESTAMP""",
            (str(campaign_id), owner_id, character_id),
        )
        binding = vk_db.execute(
            "SELECT peer_id FROM realm_vk_campaigns WHERE campaign_id = ?",
            (str(campaign_id),),
        ).fetchone()
        if binding:
            vk_db.execute("""
                CREATE TABLE IF NOT EXISTS campaign_members (
                    peer_id INTEGER NOT NULL,
                    vk_user_id INTEGER NOT NULL,
                    joined_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (peer_id, vk_user_id)
                )
            """)
            vk_db.execute(
                "INSERT OR IGNORE INTO campaign_members(peer_id, vk_user_id) VALUES (?, ?)",
                (int(binding[0]), owner_id),
            )
    return {"ok": True, "campaign_id": str(campaign_id), "character_id": character_id, "vk_user_id": owner_id}


def unassign_character_from_campaign(campaign_id: str, character_id: object) -> None:
    character_id = _int_value(character_id, "ID персонажа", 1, 2_147_483_647)
    factory = get_session_factory(get_engine())
    with factory() as db:
        campaign = db.get(CampaignRow, str(campaign_id))
        if campaign is None or getattr(campaign, "status", "active") == "archived":
            raise ValueError("Активная кампания не найдена.")
    with sqlite3.connect(characters.DB_PATH) as vk_db:
        characters._campaign_state_tables(vk_db)
        owner = vk_db.execute(
            "SELECT vk_user_id FROM characters WHERE id = ?",
            (character_id,),
        ).fetchone()
        vk_db.execute(
            """DELETE FROM campaign_active_characters
               WHERE campaign_id = ? AND character_id = ?""",
            (str(campaign_id), character_id),
        )
        if owner:
            vk_db.execute(
                """INSERT OR REPLACE INTO campaign_character_exclusions
                   (campaign_id, vk_user_id) VALUES (?, ?)""",
                (str(campaign_id), int(owner[0])),
            )


def create_location(campaign_id: str, payload: dict[str, Any]) -> None:
    name = str(payload.get("name") or "").strip()
    description = str(payload.get("description") or "").strip()
    if not name or len(name) > 100:
        raise ValueError("Название локации должно содержать от 1 до 100 символов.")
    if len(description) > 5000:
        raise ValueError("Описание локации слишком длинное.")
    factory = get_session_factory(get_engine())
    with factory() as db:
        campaign = db.get(CampaignRow, str(campaign_id))
        if campaign is None or getattr(campaign, "status", "active") == "archived":
            raise ValueError("Активная кампания не найдена.")
        exists = db.query(LocationRow).filter_by(campaign_id=str(campaign_id), name=name).first()
        if exists:
            raise ValueError("Локация с таким именем уже существует в этой кампании.")
        db.add(LocationRow(
            campaign_id=str(campaign_id),
            name=name,
            description=description,
            arrival_hook=str(payload.get("arrival_hook") or "")[:2000],
            connections=[],
            exit_aliases={},
            npcs_present=[],
            items_available=[],
            item_descriptions={},
            state_flags={},
            unlocked_exits=[],
            generated=False,
            combat_zones=[],
            combat_triggers={},
            npc_roles={},
        ))
        if not campaign.current_location:
            campaign.current_location = name
        db.commit()


def update_location(campaign_id: str, location_name: str, payload: dict[str, Any]) -> None:
    new_name = str(payload.get("name") or location_name).strip()
    description = str(payload.get("description") or "").strip()
    connections = payload.get("connections", [])
    if not isinstance(connections, list) or any(
        not isinstance(item, str) or not item.strip() for item in connections
    ):
        raise ValueError("Переходы должны быть списком непустых названий.")
    connections = list(dict.fromkeys(item.strip()[:100] for item in connections))
    if not new_name or len(new_name) > 100 or len(description) > 5000:
        raise ValueError("Проверь название и описание локации.")
    factory = get_session_factory(get_engine())
    with factory() as db:
        campaign = db.get(CampaignRow, str(campaign_id))
        if campaign is None or getattr(campaign, "status", "active") == "archived":
            raise ValueError("Активная кампания не найдена.")
        location = db.query(LocationRow).filter_by(
            campaign_id=str(campaign_id), name=str(location_name)
        ).first()
        if location is None:
            raise ValueError("Локация не найдена в этой кампании.")
        duplicate = db.query(LocationRow).filter_by(
            campaign_id=str(campaign_id), name=new_name
        ).first()
        if duplicate is not None and duplicate.id != location.id:
            raise ValueError("Локация с таким именем уже существует.")
        old_name = location.name
        location.name = new_name
        location.description = description
        location.arrival_hook = str(payload.get("arrival_hook") or "")[:2000]
        location.connections = connections
        campaign = db.get(CampaignRow, str(campaign_id))
        if campaign is not None and campaign.current_location == old_name:
            campaign.current_location = new_name
        if old_name != new_name:
            for other in db.query(LocationRow).filter_by(campaign_id=str(campaign_id)).all():
                if other.id == location.id:
                    continue
                other.connections = [
                    new_name if item == old_name else item
                    for item in (other.connections or [])
                ]
        db.commit()


def create_npc(campaign_id: str, payload: dict[str, Any]) -> int:
    name = str(payload.get("name") or "").strip()
    if not name or len(name) > 100:
        raise ValueError("Имя NPC должно содержать от 1 до 100 символов.")
    factory = get_session_factory(get_engine())
    with factory() as db:
        campaign = db.get(CampaignRow, str(campaign_id))
        if campaign is None or getattr(campaign, "status", "active") == "archived":
            raise ValueError("Активная кампания не найдена.")
        if db.query(NPCRow).filter_by(campaign_id=str(campaign_id), name=name).first():
            raise ValueError("NPC с таким именем уже существует.")
        npc = NPCRow(
            campaign_id=str(campaign_id),
            name=name,
            race="Human",
            char_class=None,
            level=1,
            ability_scores={"STR": 10, "DEX": 10, "CON": 10, "INT": 10, "WIS": 10, "CHA": 10},
            hp=10,
            max_hp=10,
            ac=10,
            disposition="neutral",
            is_alive=True,
            description=str(payload.get("description") or "")[:5000],
            personality=str(payload.get("personality") or "")[:3000],
            location_name=str(payload.get("location_name") or "").strip() or None,
            aliases=[],
            secrets=[],
            knowledge=[],
            dialogue_history=[],
            stat_block_json=None,
        )
        db.add(npc)
        db.commit()
        return int(npc.id)


def update_npc(npc_id: int, payload: dict[str, Any]) -> None:
    if not _realmai_db_exists():
        raise ValueError("База RealmAI ещё не создана.")
    scores_raw = payload.get("ability_scores") or {}
    scores = AbilityScores(
        STR=_int_value(scores_raw.get("STR", 10), "СИЛ", 1, 30),
        DEX=_int_value(scores_raw.get("DEX", 10), "ЛОВ", 1, 30),
        CON=_int_value(scores_raw.get("CON", 10), "ТЕЛ", 1, 30),
        INT=_int_value(scores_raw.get("INT", 10), "ИНТ", 1, 30),
        WIS=_int_value(scores_raw.get("WIS", 10), "МДР", 1, 30),
        CHA=_int_value(scores_raw.get("CHA", 10), "ХАР", 1, 30),
    )
    race_raw = str(payload.get("race") or "Human").strip()
    try:
        race = Race(race_raw)
    except ValueError as exc:
        raise ValueError(f"Неизвестная раса движка: {race_raw}") from exc
    class_raw = str(payload.get("char_class") or "").strip()
    try:
        char_class = CharacterClass(class_raw) if class_raw else None
    except ValueError as exc:
        raise ValueError(f"Неизвестный класс движка: {class_raw}") from exc
    disposition_raw = str(payload.get("disposition") or "neutral").strip().lower()
    try:
        disposition = NPCDisposition(disposition_raw)
    except ValueError as exc:
        raise ValueError("Недопустимое отношение NPC.") from exc

    # Structured stat-block editing (Stage 5): a present ``stat_block`` key
    # is validated through the same layer as import; invalid fields are
    # reported by name instead of silently dropped.
    validated_block: dict[str, Any] | None = None
    if "stat_block" in payload:
        raw_block = payload.get("stat_block")
        if raw_block is None:
            validated_block = None
        else:
            result = validate_stat_block(raw_block)
            if not result["valid"]:
                details = "; ".join(
                    f"{e['field']}: {e['message']}" for e in result["errors"][:5]
                )
                raise ValueError(f"Статблок NPC не прошёл проверку: {details}")
            validated_block = result["stat_block"]

    factory = get_session_factory(get_engine())
    with factory() as db:
        row = db.get(NPCRow, npc_id)
        if row is None:
            raise ValueError("NPC не найден.")
        campaign = db.get(CampaignRow, row.campaign_id)
        if campaign is None or getattr(campaign, "status", "active") == "archived":
            raise ValueError("Нельзя редактировать NPC архивной кампании.")
        row.name = str(payload.get("name") or row.name).strip()[:100]
        if not row.name:
            raise ValueError("Имя NPC не может быть пустым.")
        row.race = race.value
        row.char_class = char_class.value if char_class else None
        row.level = _int_value(payload.get("level", row.level), "Уровень", 1, 20)
        row.ability_scores = scores.model_dump()
        row.hp = _int_value(payload.get("hp", row.hp), "Текущие HP", 0, 9999)
        row.max_hp = _int_value(payload.get("max_hp", row.max_hp), "Максимум HP", 1, 9999)
        if row.hp > row.max_hp:
            raise ValueError("Текущие HP не могут превышать максимум HP.")
        row.ac = _int_value(payload.get("ac", row.ac), "КД", 0, 50)
        row.disposition = disposition.value
        row.description = str(payload.get("description") or "")[:5000]
        row.personality = str(payload.get("personality") or "")[:3000]
        row.goal = str(payload.get("goal") or "")[:500]
        row.location_name = str(payload.get("location_name") or "").strip() or None
        if "stat_block" in payload:
            row.stat_block_json = (
                json.dumps(validated_block, ensure_ascii=False) if validated_block else None
            )
            # Flat fields not sent by the editor follow the block.
            if validated_block:
                if "ac" not in payload and validated_block.get("armor_class") is not None:
                    row.ac = int(validated_block["armor_class"])
                if "max_hp" not in payload and validated_block.get("hit_points") is not None:
                    row.max_hp = int(validated_block["hit_points"])
                    if row.hp > row.max_hp:
                        row.hp = row.max_hp
        db.commit()


def list_player_characters() -> list[dict[str, Any]]:
    path = Path(characters.DB_PATH)
    if not path.exists():
        return []
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "characters" not in tables:
            return []
        rows = db.execute(
            "SELECT id, vk_user_id, name, data FROM characters WHERE active=1 ORDER BY name"
        ).fetchall()
    result = []
    for character_id, vk_user_id, name, raw in rows:
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        state = data.get("game_state") if isinstance(data.get("game_state"), dict) else {}
        hp = state.get("current_hp")
        if hp is None:
            hp = data.get("hp") or 0
        maximum = state.get("max_hp")
        if maximum is None:
            maximum = data.get("max_hp") or 0
        result.append({
            "id": character_id,
            "vk_user_id": vk_user_id,
            "name": name,
            "char_class": data.get("class") or "",
            "race": data.get("race") or "",
            "level": data.get("level") or "",
            "portrait_url": (
                f"/portraits/{character_id}?v={(PORTRAITS_DIR / f'{character_id}.webp').stat().st_mtime_ns}"
                if (PORTRAITS_DIR / f"{character_id}.webp").is_file()
                else ""
            ),
            "hp": _try_int(hp),
            "max_hp": _try_int(maximum),
            "ac": _try_int(data.get("armor_class")),
            "ability_scores": {
                key: _try_int(data.get(key)) or 10
                for key in ("strength", "dexterity", "constitution", "intelligence", "wisdom", "charisma")
            },
        })
    return result




def _display_lines(value: object, *, limit: int = 80) -> list[str]:
    """Normalize optional imported PDF text into safe display lines."""
    if value is None:
        return []
    if isinstance(value, list):
        raw = [str(x).strip() for x in value if x is not None and str(x).strip()]
    elif isinstance(value, dict):
        raw = [
            f"{str(k).strip()}: {str(v).strip()}"
            for k, v in value.items()
            if str(k).strip() and str(v).strip()
        ]
    else:
        raw = [line.strip(" •\t-") for line in str(value).splitlines() if line.strip(" •\t-")]
        if len(raw) == 1 and len(raw[0]) > 220:
            raw = [raw[0]]
    return raw[:limit]


def _hit_dice_used_state(
    data: dict[str, Any], state: dict[str, Any], sheet: dict[str, Any]
) -> dict[str, int]:
    candidates = [state.get("hit_dice_used"), sheet.get("hit_dice_used")]
    export = data.get("dice20_export") if isinstance(data.get("dice20_export"), dict) else {}
    export_character = export.get("character") if isinstance(export.get("character"), dict) else {}
    runtime = export_character.get("runtimeState") if isinstance(export_character.get("runtimeState"), dict) else {}
    candidates.append(runtime.get("hitDiceUsedPerClass"))
    raw = next((item for item in candidates if isinstance(item, dict)), {})
    return {
        str(key): max(0, _dice20_int(value, 0) or 0)
        for key, value in raw.items()
    }


def _legacy_hit_dice_from_class(data: dict[str, Any], sheet: dict[str, Any]) -> str:
    raw = str(data.get("hit_dice") or sheet.get("hit_dice") or "").strip()
    if raw:
        return raw
    class_id = sheet.get("class_id") or data.get("class_id")
    class_name = data.get("class") or ""
    export = data.get("dice20_export") if isinstance(data.get("dice20_export"), dict) else {}
    character = export.get("character") if isinstance(export.get("character"), dict) else {}
    class_data = character.get("class") if isinstance(character.get("class"), dict) else {}
    die_size = _dice20_hit_die_size(class_id, class_name, class_data)
    level = _dice20_int(data.get("level"), _dice20_int(sheet.get("level"), 0)) or 0
    return f"{level}d{die_size}" if level > 0 and die_size else ""


def _build_hit_dice_tracker(
    data: dict[str, Any], state: dict[str, Any], sheet: dict[str, Any]
) -> list[dict[str, Any]]:
    hit_dice = _legacy_hit_dice_from_class(data, sheet)
    match = re.fullmatch(r"\s*(\d+)\s*[dD]\s*(\d+)\s*", hit_dice)
    if not match:
        return []
    total, die_size = int(match.group(1)), int(match.group(2))
    if total < 1 or total > 20 or die_size not in {4, 6, 8, 10, 12, 20}:
        return []
    used_map = _hit_dice_used_state(data, state, sheet)
    class_id = str(sheet.get("class_id") or data.get("class_id") or "").strip()
    if not class_id:
        export = data.get("dice20_export") if isinstance(data.get("dice20_export"), dict) else {}
        character = export.get("character") if isinstance(export.get("character"), dict) else {}
        class_data = character.get("class")
        class_id = str(class_data.get("id") or "") if isinstance(class_data, dict) else str(class_data or "")
    class_name = str(data.get("class") or "")
    used = used_map.get(class_id, used_map.get(class_id.casefold(), 0))
    used = min(total, max(0, used))
    return [{
        "class_id": class_id or "primary",
        "class_name": class_name,
        "die": f"d{die_size}",
        "total": total,
        "used": used,
    }]


def update_player_character_hit_dice(character_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    """Persist the number of spent Hit Dice for the character's primary class."""
    path = Path(characters.DB_PATH)
    if not path.exists():
        raise ValueError("Файл campaign.db не найден.")
    with sqlite3.connect(path) as db:
        row = db.execute(
            "SELECT data FROM characters WHERE id=? AND active=1",
            (character_id,),
        ).fetchone()
        if row is None:
            raise ValueError("Персонаж не найден или архивирован.")
        try:
            data = json.loads(row[0])
        except (ValueError, TypeError) as exc:
            raise ValueError("Данные персонажа повреждены.") from exc
        if not isinstance(data, dict):
            raise ValueError("Данные персонажа имеют неверный формат.")
        sheet = data.get("dice20_sheet") if isinstance(data.get("dice20_sheet"), dict) else {}
        state = data.get("game_state") if isinstance(data.get("game_state"), dict) else {}
        tracker = _build_hit_dice_tracker(data, state, sheet)
        if not tracker:
            raise ValueError("Не удалось определить количество и размер костей хитов для этого класса.")
        entry = tracker[0]
        used = _int_value(payload.get("used"), "Использованные кости хитов", 0, entry["total"])
        class_id = str(payload.get("class_id") or entry["class_id"])
        if class_id != entry["class_id"]:
            raise ValueError("Неизвестный класс в счётчике костей хитов.")
        used_map = _hit_dice_used_state(data, state, sheet)
        used_map[class_id] = used
        state["hit_dice_used"] = used_map
        data["game_state"] = state
        sheet["hit_dice_used"] = used_map
        data["dice20_sheet"] = sheet
        export = data.get("dice20_export")
        if isinstance(export, dict):
            character = export.get("character")
            if isinstance(character, dict):
                runtime = character.get("runtimeState")
                if not isinstance(runtime, dict):
                    runtime = {}
                    character["runtimeState"] = runtime
                runtime["hitDiceUsedPerClass"] = used_map
        db.execute(
            "UPDATE characters SET data=? WHERE id=?",
            (json.dumps(data, ensure_ascii=False), character_id),
        )
        db.commit()
    return {
        "ok": True,
        "used": used,
        "total": entry["total"],
        "hit_dice": _legacy_hit_dice_from_class(data, sheet),
    }


def _character_owner_id(character_id: int) -> int | None:
    try:
        with characters.connect() as db:
            row = db.execute(
                "SELECT vk_user_id FROM characters WHERE id=? AND active=1",
                (int(character_id),),
            ).fetchone()
        return int(row[0]) if row else None
    except Exception:
        return None


def _pending_levelup(character_id: int, *, backfill: bool = True) -> list[dict[str, Any]]:
    """Pending ASI/feat choices for the sheet UI (backfills legacy levels)."""
    owner = _character_owner_id(character_id)
    if owner is None:
        return []
    try:
        from app import levelup as levelup_module

        levelup_module.init_levelup()
        if backfill:
            levelup_module.backfill_choices(owner, int(character_id))
        return [
            {"id": int(r["id"]), "level": int(r["level"])}
            for r in levelup_module.pending_choices(owner, int(character_id))
        ]
    except Exception:
        return []


def levelup_state(character_id: int) -> dict[str, Any] | None:
    owner = _character_owner_id(character_id)
    if owner is None:
        return None
    return {
        "character_id": int(character_id),
        "vk_user_id": owner,
        "pending": _pending_levelup(character_id),
    }


def apply_levelup_choice_web(character_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    """Apply a level-up choice from the panel (structured or text selection)."""
    from app import levelup as levelup_module

    owner = _character_owner_id(character_id)
    if owner is None:
        raise ValueError("Персонаж не найден.")
    selection = str(payload.get("selection") or "").strip()
    if not selection:
        bonuses = payload.get("bonuses") if isinstance(payload.get("bonuses"), dict) else {}
        if bonuses:
            items = [(str(k).upper(), int(v)) for k, v in bonuses.items()]
            if len(items) == 1 and items[0][1] == 2:
                selection = f"+2 {items[0][0]}"
            elif len(items) == 2 and all(v == 1 for _k, v in items):
                selection = f"+1 {items[0][0]} {items[1][0]}"
        if not selection and payload.get("feat"):
            feat_raw = str(payload["feat"]).strip()
            feat = next(
                (f for f in levelup_module.FEATS
                 if f["id"] == feat_raw or f["name"].casefold() == feat_raw.casefold()),
                None,
            )
            selection = f"черта {feat['name']}" if feat else f"черта {feat_raw}"
    if not selection:
        raise ValueError("Не указан выбор улучшения.")
    levelup_module.init_levelup()
    levelup_module.backfill_choices(owner, int(character_id))
    ok, message = levelup_module.apply_choice(owner, int(character_id), selection)
    if not ok:
        raise ValueError(message)
    return {
        "ok": True,
        "message": message,
        "character": get_player_character_detail(character_id),
    }


def level_up_next(character_id: int) -> dict[str, Any]:
    """Panel "level up" button: grant XP to the next level threshold."""
    owner = _character_owner_id(character_id)
    if owner is None:
        raise ValueError("Персонаж не найден.")
    row = characters.get_character(owner, int(character_id))
    if not row:
        raise ValueError("Персонаж не найден.")
    data = json.loads(row[2])
    game_state = data.get("game_state") if isinstance(data.get("game_state"), dict) else {}
    try:
        level = int(data.get("level") or game_state.get("level") or 1)
    except (TypeError, ValueError):
        level = 1
    level = max(1, min(20, level))
    if level >= 20:
        raise ValueError("Персонаж уже максимального (20) уровня.")
    try:
        xp = max(int(data.get("experience") or 0), int(game_state.get("experience") or 0))
    except (TypeError, ValueError):
        xp = 0
    from engine.character import XP_THRESHOLDS

    needed = int(XP_THRESHOLDS[level + 1]) - xp
    if needed <= 0:
        needed = 1
    ok, message = characters.adjust_experience(owner, int(character_id), needed)
    if not ok:
        raise ValueError(message)
    return {
        "ok": True,
        "message": message,
        "character": get_player_character_detail(character_id),
    }


FEATURE_RU_INFO: dict[str, tuple[str, str]] = {
    # Racial traits
    "Darkvision": ("Тёмное зрение", "Видите в полутьме на расстоянии до 60 футов так, будто там яркий свет, а в темноте — как в полутьме."),
    "Keen Senses": ("Острые чувства", "Вы владеете навыком Восприятие."),
    "Fey Ancestry": ("Наследие фей", "Преимущество на спасбросках от очарования."),
    "Dwarven Resilience": ("Дварфская стойкость", "Преимущество на спасбросках от яда и сопротивление урону ядом."),
    "Stonecunning": ("Каменная экспертиза", "Двойной бонус мастерства на проверки Истории, связанные с каменной кладкой."),
    "Lucky": ("Удачливость", "Выпадение натуральной единицы на кубе d20 при атаке, проверке или спасброске можно перебросить."),
    "Brave": ("Отвага", "Преимущество на спасбросках от страха."),
    "Halfling Nimbleness": ("Ловкость полурослика", "Вы можете проходить сквозь пространство существа на размер больше вашего."),
    "Relentless Endurance": ("Непоколебимая живучесть", "Один раз за долгий отдых падение до 0 хитов оставляет вас с 1 хитом."),
    "Savage Attacks": ("Дикие атаки", "На критическом удаке оружием добавляется ещё одна кость урона."),
    "Gnome Cunning": ("Гномья хитрость", "Преимущество на спасбросках Интеллекта, Мудрости и Харизмы от магии."),
    "Hellish Resistance": ("Адское сопротивление", "Сопротивление урону огнём."),
    "Infernal Legacy": ("Адское наследие", "Вы знаете заговор thaumaturgy (чудеса)."),
    "Faerie Magic": ("Магия фей", "Вы знаете заговор dancing lights (пляшущие огни). С 3 уровня раз в долгий отдых — faerie fire (огненная феерия), с 5 уровня — greater invisibility (высшая невидимость). Заклинания накладываются от Харизмы."),
    "Flight": ("Полёт", "У вас есть скорость полёта, равная скорости ходьбы."),
    "Magic Resistance": ("Сопротивление магии", "Преимущество на всех спасбросках от заклинаний."),
    # Class features (level 1)
    "Rage": ("Ярость", "Бонусным действием входите в ярость: +урон оружием, сопротивление дробящему, колющему и режущему урону; нельзя колдовать. Число использований равно бонусу мастерства за долгий отдых."),
    "Unarmored Defense": ("Защита без доспеха", "Без доспеха КД = 10 + модификатор Ловкости + модификатор Телосложения (у монаха — Мудрости вместо Телосложения)."),
    "Fighting Style": ("Стиль боя", "Вы принимаете особый боевой стиль."),
    "Second Wind": ("Второе дыхание", "Бонусным действием восстанавливаете 1d10 + уровень бойца хитов; использований — бонус мастерства за долгий отдых."),
    "Action Surge": ("Всплеск действий", "Один раз за долгий отдых (дважды с 17 уровня) — одно дополнительное действие."),
    "Arcane Recovery": ("Восстановление чар", "Во время короткого отдыха один раз в день восстанавливаете ячейки заклинаний суммарного уровня до половины уровня волшебника."),
    "Spellcasting": ("Накладывание заклинаний", "Вы можете накладывать заклинания своего класса от указанной характеристики."),
    "Sneak Attack": ("Исподтишка", "Один раз за ход добавляете урон, если у вас преимущество на атаку или рядом с целью ваш союзник."),
    "Expertise": ("Экспертиза", "Двойной бонус мастерства на два выбранных навыка."),
    "Thieves' Cant": ("Воровское арго", "Вы знаете тайный жаргон и шифры воров."),
    "Divine Domain": ("Божественный домен", "Выберите домен, дающий дополнительные заклинания и черты."),
    "Favored Enemy": ("Избранный враг", "Преимущество на проверки Выживания при выслеживании и знания о выбранном типе врагов."),
    "Natural Explorer": ("Природный следопыт", "Вы искусны в путешествиях и выживании в выбранной местности."),
    "Bardic Inspiration": ("Вдохновение барда", "Бонусным действием даёте союзнику кость вдохновения на проверку, атаку или спасбросок."),
    "Druidic": ("Друидический", "Вы знаете тайный язык друидов."),
    "Magical Tinkering": ("Магическая возня", "Наполняете крошечный немагический объект минорным магическим эффектом."),
    "Otherworldly Patron": ("Иной покровитель", "Вы заключили договор с потусторонним существом."),
    "Pact Magic": ("Магия договора", "Накладывание заклинаний от Харизмы по договору."),
    "Martial Arts": ("Боевые искусства", "Для безоружных ударов и монашеского оружия можно использовать Ловкость."),
    "Divine Sense": ("Божественное чутьё", "Чувствуете поблизости небожителей, исчадий и нежить."),
    "Lay on Hands": ("Возложение рук", "Запас исцеления, равный пятикратному уровню паладина."),
    "Sorcerous Origin": ("Источник колдовства", "Ваша врождённая магия даёт дополнительные черты."),
    # Subclass mechanics
    "Improved Critical": ("Улучшенный критический удар", "Атаки оружием критичны при броске 19 или 20."),
    "Disciple of Life": ("Ученик жизни", "Лечащие заклинания восстанавливают дополнительно 2 хита + уровень заклинания."),
    "Colossus Slayer": ("Убийца колоссов", "Раз за ход +1d8 урона уже раненой цели."),
    "Draconic Resilience": ("Драконья стойкость", "КД +1; максимум хитов растёт на 1 за уровень чародея."),
    "Dark One's Blessing": ("Благословение Тёмного", "Убив врага, получаете временные хиты: модификатор Харизмы + уровень чернокнижника."),
    "Giant's Power": ("Сила великана", "В ярости досягаемость +5 футов; удары оружием дополнительно наносят урон выбранной стихии (огонь, холод, кислота, молния или гром), равный бонусу ярости."),
    "Elemental Cleaver": ("Стихийный тесак", "В ярости при попадании оружием та же стихийная энергия раскалывает другого врага рядом с целью."),
    "Mighty Impel": ("Могучий толчок", "В ярости при попадании можно отшвырнуть существо или объект; метательные предметы наносят дополнительный урон."),
    "Giant's Stature": ("Статура великана", "В ярости вы становитесь крупнее и сильнее как настоящий гигант."),
}


_FEATURE_SOURCE_RU = {
    "Fairy": "Фея", "Barbarian": "Варвар", "Fighter": "Воин",
    "Wizard": "Волшебник", "Rogue": "Плут", "Cleric": "Жрец",
    "Ranger": "Следопыт", "Bard": "Бард", "Druid": "Друид",
    "Monk": "Монах", "Paladin": "Паладин", "Sorcerer": "Чародей",
    "Warlock": "Чернокнижник", "Artificer": "Изобретатель",
    "Elf": "Эльф", "Dwarf": "Дварф", "Halfling": "Полурослик",
    "Half-Orc": "Полуорк", "Gnome": "Гном", "Tiefling": "Тифлинг",
    "Human": "Человек",
}


def _translate_feature_details(entries: object) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        item = dict(entry)
        ru = FEATURE_RU_INFO.get(str(item.get("name") or ""))
        if ru:
            item["name"], item["description"] = ru
        source_ru = _FEATURE_SOURCE_RU.get(str(item.get("source") or ""))
        if source_ru:
            item["source"] = source_ru
        result.append(item)
    return result


def _translate_feature_lines(lines: object) -> list[str]:
    result: list[str] = []
    for line in lines or []:
        text = str(line)
        name = text.split(" — ")[0].strip()
        ru = FEATURE_RU_INFO.get(name)
        result.append(f"{ru[0]} — {ru[1]}" if ru else text)
    return result


def _custom_feature_effect(preset: str, value: Any) -> tuple[str, Any]:
    """Map a panel custom-feature preset to an engine (effect_type, value)."""
    from engine.character.enums import Skill as _Skill
    from engine.inventory import DamageType as _DT

    preset = str(preset or "flavor").strip()
    if preset == "resistance":
        text = str(value or "").strip()
        for member in _DT:
            if text.casefold() in (member.value.casefold(), member.name.casefold()):
                return "damage_resistance", member.value.casefold()
        from app.character_builder import _DAMAGE_TYPE_RU

        for member, ru in _DAMAGE_TYPE_RU.items():
            if text.casefold() == ru.casefold():
                return "damage_resistance", member.value.casefold()
        raise ValueError("Тип урона для сопротивления не найден (например: огонь, холод, яд).")
    if preset == "skill":
        from app.character_builder import SKILL_BY_RU

        skill = SKILL_BY_RU.get(str(value or "").strip().casefold())
        if skill is None:
            try:
                skill = _Skill(str(value).strip())
            except ValueError as exc:
                raise ValueError("Навык не найден (например: Восприятие, Атлетика).") from exc
        return "skill_proficiency", skill.value
    if preset == "darkvision":
        try:
            feet = int(value or 60)
        except (TypeError, ValueError) as exc:
            raise ValueError("Тёмное зрение: укажи футы числом.") from exc
        return "darkvision", max(10, min(120, feet))
    if preset == "bonus_damage":
        try:
            amount = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("Бонус к урону должен быть целым числом 1–5.") from exc
        if not 1 <= amount <= 5:
            raise ValueError("Бонус к урону должен быть от 1 до 5.")
        return "bonus_damage", amount
    if preset == "flavor":
        return "custom_flavor", 1
    raise ValueError(f"Неизвестный пресет умения: {preset}.")


def add_custom_feature(character_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    """Add a player-made ability to the sheet (panel editor, Stage 8)."""
    owner = _character_owner_id(character_id)
    if owner is None:
        raise ValueError("Персонаж не найден.")
    name = str(payload.get("name") or "").strip()[:80]
    description = str(payload.get("description") or "").strip()[:500]
    if not name:
        raise ValueError("Укажи название умения.")
    effect_type, effect_value = _custom_feature_effect(
        str(payload.get("preset") or "flavor"), payload.get("value")
    )
    entry = {
        "name": name, "description": description,
        "effect_type": effect_type, "effect_value": effect_value,
    }

    def mutate(data: dict[str, Any]) -> None:
        custom = data.get("custom_features") if isinstance(data.get("custom_features"), list) else []
        custom = [c for c in custom if not (isinstance(c, dict) and c.get("name") == name)]
        custom.append(entry)
        data["custom_features"] = custom
        sheet = data.get("dice20_sheet") if isinstance(data.get("dice20_sheet"), dict) else {}
        sheet_custom = sheet.get("custom_features") if isinstance(sheet.get("custom_features"), list) else []
        sheet_custom = [c for c in sheet_custom if not (isinstance(c, dict) and c.get("name") == name)]
        sheet_custom.append(entry)
        sheet["custom_features"] = sheet_custom
        try:
            level_now = int(data.get("level") or 1)
        except (TypeError, ValueError):
            level_now = 1
        details = sheet.get("feature_details") if isinstance(sheet.get("feature_details"), list) else []
        details = [d for d in details if not (isinstance(d, dict) and d.get("name") == name and d.get("source") == "Своё умение")]
        details.append({
            "id": f"custom-{name.casefold().replace(' ', '-')}",
            "name": name, "level": max(1, min(20, level_now)),
            "source": "Своё умение", "description": description,
            "resource": None, "activation": [],
        })
        sheet["feature_details"] = details
        data["dice20_sheet"] = sheet
        if effect_type == "skill_proficiency":
            from app.character_builder import SKILL_NAME_RU
            from engine.character.enums import Skill as _Skill

            for skill_row in sheet.get("skills") or []:
                try:
                    skill_row["proficient"] = bool(skill_row.get("proficient")) or SKILL_NAME_RU[_Skill(str(effect_value))] == skill_row.get("name")
                except Exception:
                    pass
            from app import levelup as _levelup

            scores = {}
            for code in _levelup.ABILITY_CODES:
                word = _levelup._ABILITY_WORD[code]
                raw = data.get(word) or (sheet.get("ability_scores") or {}).get(word, 10)
                try:
                    scores[code] = int(raw)
                except (TypeError, ValueError):
                    scores[code] = 10
            _levelup.recompute_derived(data, scores, scores, old_level=level_now, new_level=level_now)

    ok, _result = characters.update_character_data(owner, int(character_id), mutate)
    if not ok:
        raise ValueError("Персонаж не найден.")
    return {"ok": True, "character": get_player_character_detail(character_id)}


def delete_custom_feature(character_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    owner = _character_owner_id(character_id)
    if owner is None:
        raise ValueError("Персонаж не найден.")
    name = str(payload.get("name") or "").strip()
    if not name:
        raise ValueError("Не указано название умения.")

    def mutate(data: dict[str, Any]) -> None:
        for holder in (data, data.get("dice20_sheet") or {}):
            if isinstance(holder.get("custom_features"), list):
                holder["custom_features"] = [
                    c for c in holder["custom_features"]
                    if not (isinstance(c, dict) and c.get("name") == name)
                ]
        sheet = data.get("dice20_sheet") or {}
        if isinstance(sheet.get("feature_details"), list):
            sheet["feature_details"] = [
                d for d in sheet["feature_details"]
                if not (isinstance(d, dict) and d.get("name") == name and d.get("source") == "Своё умение")
            ]
            data["dice20_sheet"] = sheet

    ok, _result = characters.update_character_data(owner, int(character_id), mutate)
    if not ok:
        raise ValueError("Персонаж не найден.")
    return {"ok": True, "character": get_player_character_detail(character_id)}


def _campaign_factions(campaign_id: str) -> list[dict[str, Any]]:
    try:
        from app import factions as factions_module

        factions_module.init_factions()
        return factions_module.list_clocks(str(campaign_id))
    except Exception:
        return []


def campaign_factions_action(campaign_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    from app import factions as factions_module

    factions_module.init_factions()
    action = str(payload.get("action") or "create").strip()
    if action == "create":
        clock = factions_module.create_clock(
            str(campaign_id), str(payload.get("name") or ""),
            total=_try_int(payload.get("total")) or 6,
            note=str(payload.get("note") or ""),
        )
        return {"ok": True, "clock": clock, "factions": factions_module.list_clocks(str(campaign_id))}
    if action == "adjust":
        clock = factions_module.adjust_clock(
            str(campaign_id), _int_value(payload.get("id"), "ID часов", 1, 2_147_483_647),
            int(payload.get("delta") or 0),
        )
        return {"ok": True, "clock": clock, "factions": factions_module.list_clocks(str(campaign_id))}
    if action == "delete":
        factions_module.delete_clock(
            str(campaign_id), _int_value(payload.get("id"), "ID часов", 1, 2_147_483_647)
        )
        return {"ok": True, "factions": factions_module.list_clocks(str(campaign_id))}
    raise ValueError(f"Неизвестное действие с часами фракций: {action}.")


def get_player_character_detail(character_id: int) -> dict[str, Any] | None:
    """Return a normalized, read-only view of one imported VK character."""
    path = Path(characters.DB_PATH)
    if not path.exists():
        return None
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
        row = db.execute(
            "SELECT id, vk_user_id, name, data FROM characters WHERE id=? AND active=1",
            (character_id,),
        ).fetchone()
    if row is None:
        return None

    cid, vk_user_id, name, raw = row
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    character = {"id": cid, "name": name, "data": data}
    state = characters.get_game_state(character)
    fields = data.get("fields") if isinstance(data.get("fields"), dict) else {}

    def first_value(*values: object) -> object:
        return next((v for v in values if v not in (None, "")), None)

    def number(value: object, fallback: int | None = None) -> int | None:
        if value in (None, ""):
            return fallback
        match = re.search(r"[+-]?\d+", str(value))
        if not match:
            return fallback
        try:
            return int(match.group(0))
        except ValueError:
            return fallback

    ability_keys = {
        "strength": "STR", "dexterity": "DEX", "constitution": "CON",
        "intelligence": "INT", "wisdom": "WIS", "charisma": "CHA",
    }
    ability_labels = {
        "strength": "Сила", "dexterity": "Ловкость", "constitution": "Телосложение",
        "intelligence": "Интеллект", "wisdom": "Мудрость", "charisma": "Харизма",
    }
    # Dice20 imports keep a canonical nested sheet and the original export.
    # Older/imported rows may have those values even when legacy top-level fields
    # are absent, so use them as fallbacks for the visible ability strip.
    dice20_sheet_data = (
        data.get("dice20_sheet") if isinstance(data.get("dice20_sheet"), dict) else {}
    )
    dice20_export_data = (
        data.get("dice20_export") if isinstance(data.get("dice20_export"), dict) else {}
    )
    export_character = (
        dice20_export_data.get("character")
        if isinstance(dice20_export_data.get("character"), dict) else {}
    )
    nested_ability_sources = [
        dice20_sheet_data.get("ability_scores"),
        data.get("ability_scores"),
        export_character.get("abilityScores"),
    ]

    def nested_ability_value(key: str, code: str) -> object:
        aliases = (key, code, code.casefold(), ability_labels[key])
        for source in nested_ability_sources:
            if not isinstance(source, dict):
                continue
            for alias in aliases:
                candidate = source.get(alias)
                if isinstance(candidate, dict):
                    candidate = first_value(
                        candidate.get("score"), candidate.get("value")
                    )
                if candidate not in (None, ""):
                    return candidate
        return None

    ability_scores: dict[str, dict[str, Any]] = {}
    for key, code in ability_keys.items():
        aliases = getattr(characters, "_ABILITY_ALIASES", {}).get(key, (key,))
        raw_score = first_value(
            data.get(key),
            characters._field_value(fields, *aliases),
            nested_ability_value(key, code),
        )
        score = number(raw_score)
        ability_scores[code] = {
            "key": key,
            "label": ability_labels[key],
            "score": score,
            "modifier": (score - 10) // 2 if score is not None else None,
        }

    skill_abilities = {
        "Атлетика": "СИЛ", "Акробатика": "ЛОВ", "Ловкость рук": "ЛОВ",
        "Скрытность": "ЛОВ", "Восприятие": "МДР", "Выживание": "МДР",
        "Медицина": "МДР", "Проницательность": "МДР", "Уход за животными": "МДР",
        "История": "ИНТ", "Природа": "ИНТ", "Расследование": "ИНТ",
        "Религия": "ИНТ", "Магия": "ИНТ", "Выступление": "ХАР",
        "Запугивание": "ХАР", "Обман": "ХАР", "Убеждение": "ХАР",
    }
    skills = [
        {
            "name": skill,
            "ability": ability,
            "bonus": characters.get_skill_bonus(character, skill.casefold()),
        }
        for skill, ability in skill_abilities.items()
    ]
    # Dice20 records proficiency explicitly; surface it separately from the
    # already-computed numeric bonus so the sheet can display proficiency dots.
    dice20_sheet = data.get("dice20_sheet") if isinstance(data.get("dice20_sheet"), dict) else {}
    dice20_skills = {
        str(item.get("name")): item
        for item in dice20_sheet.get("skills", [])
        if isinstance(item, dict) and item.get("name")
    }
    for entry in skills:
        if entry["bonus"] is not None:
            entry["bonus"] = int(entry["bonus"])
        raw_skill = dice20_skills.get(entry["name"])
        if raw_skill:
            entry["proficient"] = bool(raw_skill.get("proficient"))
            entry["expertise"] = bool(raw_skill.get("expertise"))

    raw_saves = data.get("saving_throws") if isinstance(data.get("saving_throws"), dict) else {}
    saving_throws = []
    for key, value in raw_saves.items():
        bonus = number(value)
        if bonus is not None:
            saving_throws.append({"name": str(key), "bonus": bonus})

    raw_attacks = data.get("attacks") if isinstance(data.get("attacks"), list) else []
    attacks = []
    for entry in raw_attacks[:30]:
        if not isinstance(entry, dict):
            continue
        attack_name = str(entry.get("name") or "").strip()
        if not attack_name:
            continue
        attacks.append({
            "name": attack_name,
            "attack_bonus": number(entry.get("attack_bonus")),
            "damage": str(entry.get("damage") or "").strip(),
            "damage_type": str(entry.get("damage_type") or "").strip(),
            "notes": str(entry.get("notes") or "").strip(),
        })

    raw_spells = first_value(
        data.get("spells"), data.get("known_spells"), data.get("prepared_spells"),
    )
    spells = _display_lines(raw_spells, limit=100)

    raw_resources = first_value(state.get("resources"), data.get("resources"))
    resources: list[dict[str, Any]] = []
    if isinstance(raw_resources, dict):
        for resource_name, resource in raw_resources.items():
            if isinstance(resource, dict):
                current = number(first_value(resource.get("current"), resource.get("remaining")))
                maximum = number(first_value(resource.get("max"), resource.get("maximum")))
            else:
                current, maximum = None, None
            resources.append({
                "name": str(resource_name),
                "current": current,
                "max": maximum,
                "used": number(resource.get("used")) if isinstance(resource, dict) else None,
                "restore_on": str(resource.get("restore_on") or "") if isinstance(resource, dict) else "",
                "display_as": str(resource.get("display_as") or "") if isinstance(resource, dict) else "",
                "description": str(resource.get("description") or "") if isinstance(resource, dict) else "",
            })
    elif isinstance(raw_resources, list):
        for resource in raw_resources[:40]:
            if isinstance(resource, dict):
                resources.append({
                    "name": str(resource.get("name") or "Ресурс"),
                    "current": number(first_value(resource.get("current"), resource.get("remaining"))),
                    "max": number(first_value(resource.get("max"), resource.get("maximum"))),
                    "used": number(resource.get("used")),
                    "restore_on": str(resource.get("restore_on") or ""),
                    "display_as": str(resource.get("display_as") or ""),
                    "description": str(resource.get("description") or ""),
                })

    current_hp = number(state.get("current_hp"), number(data.get("hp"), 0))
    max_hp = number(state.get("max_hp"), number(data.get("max_hp"), 0))
    portrait = first_value(data.get("portrait_url"), data.get("avatar_url"), data.get("image_url"))
    portrait_url = str(portrait).strip() if isinstance(portrait, str) else ""
    local_portrait = PORTRAITS_DIR / f"{cid}.webp"
    if local_portrait.is_file():
        portrait_url = f"/portraits/{cid}?v={local_portrait.stat().st_mtime_ns}"
    elif not portrait_url.startswith(("https://", "http://")):
        portrait_url = ""

    return {
        "id": cid,
        "vk_user_id": vk_user_id,
        "name": name,
        "char_class": str(data.get("class") or characters._field_value(fields, "class", "класс") or "Класс не указан"),
        "subclass": str(data.get("subclass") or ""),
        "race": str(data.get("race") or "Раса не указана"),
        "background": str(data.get("background") or "Предыстория не указана"),
        "alignment": str(data.get("alignment") or ""),
        "level": number(data.get("level"), 1),
        "experience": number(data.get("experience")),
        "hp": current_hp or 0,
        "max_hp": max_hp or 0,
        "temp_hp": number(first_value(state.get("temporary_hp"), state.get("temp_hp")), 0) or 0,
        "ac": number(data.get("armor_class")),
        "initiative": (
            f"{characters.initiative_bonus(data):+d}"
            if characters.initiative_bonus(data) is not None
            else ""
        ),
        "speed": first_value(data.get("speed"), characters._field_value(fields, "text_14lvnq", "скорость")),
        "proficiency_bonus": first_value(data.get("proficiency_bonus"), characters._field_value(fields, "бм", "бонус мастерства")),
        "passive_perception": first_value(data.get("passive_perception"), characters._field_value(fields, "text_16wgea", "пас.восприятие")),
        "hit_dice": first_value(
            data.get("hit_dice"),
            dice20_sheet_data.get("hit_dice"),
            characters._field_value(fields, "text_12kvai", "кости хитов", "hd1"),
        ) or _legacy_hit_dice_from_class(data, dice20_sheet_data),
        "hit_dice_used": _hit_dice_used_state(data, state, dice20_sheet_data),
        "hit_dice_tracker": _build_hit_dice_tracker(data, state, dice20_sheet_data),
        "ability_scores": ability_scores,
        "skills": skills,
        "saving_throws": saving_throws,
        "attacks": attacks,
        "spells": spells,
        "resources": resources,
        "features": _translate_feature_lines(_display_lines(data.get("features"))),
        "racial_traits": _translate_feature_lines(_display_lines(data.get("racial_traits"))),
        "feats": _display_lines(data.get("feats")),
        "equipment": _display_lines(first_value(data.get("equipment"), characters._field_value(fields, "textarea_260nudr", "снаряжение", "экипировка"))),
        "extra_inventory": _display_lines(state.get("extra_inventory")),
        "languages": _display_lines(first_value(data.get("languages"), characters._field_value(fields, "textarea_259fnwq", "языки1", "языки"))),
        "conditions": _display_lines(state.get("conditions")),
        "concentration": str(state.get("concentration") or ""),
        "exhaustion": number(state.get("exhaustion"), 0),
        "notes": _display_lines(first_value(data.get("notes"), state.get("notes"))),
        "biography": _display_lines(first_value(data.get("biography"), data.get("backstory"))),
        "portrait_url": portrait_url,
        "portrait_crop": (data.get("dice20_sheet") or {}).get("portrait_crop") if isinstance(data.get("dice20_sheet"), dict) else None,
        "currency": (data.get("dice20_sheet") or {}).get("currency", {}) if isinstance(data.get("dice20_sheet"), dict) else {},
        "inventory_items": (data.get("dice20_sheet") or {}).get("inventory", []) if isinstance(data.get("dice20_sheet"), dict) else [],
        "feature_details": _translate_feature_details((data.get("dice20_sheet") or {}).get("feature_details", []) if isinstance(data.get("dice20_sheet"), dict) else []),
        "creatures": (data.get("dice20_sheet") or {}).get("creatures", []) if isinstance(data.get("dice20_sheet"), dict) else [],
        "level_history": (data.get("dice20_sheet") or {}).get("level_history", []) if isinstance(data.get("dice20_sheet"), dict) else [],
        "spell_slots": (data.get("dice20_sheet") or {}).get("spell_slots", []) if isinstance(data.get("dice20_sheet"), dict) else [],
        "weapon_masteries": (data.get("dice20_sheet") or {}).get("weapon_masteries", []) if isinstance(data.get("dice20_sheet"), dict) else [],
        "has_shield": bool((data.get("dice20_sheet") or {}).get("has_shield")) if isinstance(data.get("dice20_sheet"), dict) else False,
        "ruleset": (data.get("dice20_sheet") or {}).get("ruleset", "") if isinstance(data.get("dice20_sheet"), dict) else "",
        "has_dice20_export": isinstance(data.get("dice20_export"), dict),
        "parser_warnings": _display_lines(data.get("parser_warnings")),
        "levelup_pending": _pending_levelup(character_id),
    }



def archive_player_character(character_id: int, confirmation: object) -> dict[str, Any]:
    """Archive a selected VK character only after exact-name confirmation."""
    detail = get_player_character_detail(character_id)
    if detail is None:
        raise ValueError("Персонаж не найден или уже находится в архиве.")
    if str(confirmation or "").strip() != detail["name"]:
        raise ValueError("Имя подтверждения не совпадает. Персонаж не удалён.")
    archived = characters.archive_character_by_id(character_id)
    if archived is None:
        raise ValueError("Персонаж уже был удалён или изменён другим запросом.")
    return archived


def list_archived_player_characters() -> list[dict[str, Any]]:
    """Archived VK characters available for restore in the panel."""
    return characters.list_archived_characters()


def restore_player_character(character_id: int) -> dict[str, Any]:
    """Restore an archived VK character; campaign runtime state is kept."""
    restored = characters.restore_archived_character(character_id)
    if restored is None:
        raise ValueError("Архивный персонаж не найден или уже активен.")
    return restored


MAX_CHARACTER_JSON_BYTES = 2 * 1024 * 1024


def _dice20_name(value: object, fallback: str = "") -> str:
    if isinstance(value, dict):
        value = value.get("name") or value.get("label") or value.get("id")
    return str(value or fallback).strip()


def _dice20_int(value: object, fallback: int | None = None) -> int | None:
    if isinstance(value, bool) or value is None:
        return fallback
    match = re.search(r"[+-]?\d+", str(value))
    if not match:
        return fallback
    try:
        return int(match.group(0))
    except ValueError:
        return fallback


def _dice20_names(values: object) -> list[str]:
    if not isinstance(values, list):
        return []
    result = []
    for value in values:
        name = _dice20_name(value)
        if name and name not in result:
            result.append(name)
    return result


_DICE20_HIT_DIE_BY_CLASS = {
    "barbarian": 12, "bard": 8, "cleric": 8, "druid": 8,
    "fighter": 10, "monk": 8, "paladin": 10, "ranger": 10,
    "rogue": 8, "sorcerer": 6, "warlock": 8, "wizard": 6,
}
_DICE20_HIT_DIE_BY_RU_NAME = {
    "варвар": 12, "бард": 8, "жрец": 8, "друид": 8,
    "воин": 10, "монах": 8, "паладин": 10, "следопыт": 10,
    "плут": 8, "чародей": 6, "колдун": 8, "волшебник": 6,
}


def _dice20_hit_die_size(class_id: object, class_name: object, class_data: object = None) -> int | None:
    """Get class Hit Die from export metadata or the standard class table."""
    details = class_data if isinstance(class_data, dict) else {}
    for key in ("hitDieSize", "hitDie", "hit_die", "hitDice"):
        value = details.get(key)
        if isinstance(value, dict):
            value = value.get("size") or value.get("sides") or value.get("die")
        if value is not None:
            match = re.search(r"(?:d)?\s*(6|8|10|12)", str(value).casefold())
            if match:
                return int(match.group(1))
    normalized_id = str(class_id or "").strip().casefold()
    if normalized_id in _DICE20_HIT_DIE_BY_CLASS:
        return _DICE20_HIT_DIE_BY_CLASS[normalized_id]
    normalized_name = str(class_name or "").strip().casefold().replace("ё", "е")
    for name, size in _DICE20_HIT_DIE_BY_RU_NAME.items():
        if normalized_name == name or normalized_name.startswith(name + " "):
            return size
    return None


_DICE20_SKILL_ABILITIES = {
    "Атлетика": "strength",
    "Акробатика": "dexterity",
    "Ловкость рук": "dexterity",
    "Скрытность": "dexterity",
    "Восприятие": "wisdom",
    "Выживание": "wisdom",
    "Медицина": "wisdom",
    "Проницательность": "wisdom",
    "Уход за животными": "wisdom",
    "История": "intelligence",
    "Природа": "intelligence",
    "Расследование": "intelligence",
    "Религия": "intelligence",
    "Магия": "intelligence",
    "Выступление": "charisma",
    "Запугивание": "charisma",
    "Обман": "charisma",
    "Убеждение": "charisma",
}
_DICE20_SAVE_PROFICIENCIES = {
    "barbarian": {"strength", "constitution"},
    "bard": {"dexterity", "charisma"},
    "cleric": {"wisdom", "charisma"},
    "druid": {"intelligence", "wisdom"},
    "fighter": {"strength", "constitution"},
    "monk": {"strength", "dexterity"},
    "paladin": {"wisdom", "charisma"},
    "ranger": {"strength", "dexterity"},
    "rogue": {"dexterity", "intelligence"},
    "sorcerer": {"constitution", "charisma"},
    "warlock": {"wisdom", "charisma"},
    "wizard": {"intelligence", "wisdom"},
}

_DICE20_SAVE_ALIASES = {
    "strength": {"strength", "str", "сил", "сила", "силы"},
    "dexterity": {"dexterity", "dex", "лов", "ловкость"},
    "constitution": {"constitution", "con", "тел", "телосложение"},
    "intelligence": {"intelligence", "int", "инт", "интеллект"},
    "wisdom": {"wisdom", "wis", "мдр", "мудрость"},
    "charisma": {"charisma", "cha", "хар", "харизма"},
}


def _dice20_extra_save_abilities(values: object) -> set[str]:
    """Normalize Dice20 extra save proficiencies to canonical ability keys."""
    aliases = {
        alias: ability
        for ability, names in _DICE20_SAVE_ALIASES.items()
        for alias in names
    }
    result = set()
    for name in _dice20_names(values):
        normalized = re.sub(r"[^a-zа-яё]", "", name.casefold().replace("ё", "е"))
        ability = aliases.get(normalized)
        if ability:
            result.add(ability)
    return result


def _dice20_saving_throw_bonuses(
    ability_modifiers: dict[str, int],
    proficiency: int,
    class_id: str,
    extra_saves: object = None,
) -> dict[str, str]:
    """Build all six sheet-derived saves; never ask the language model to infer them."""
    proficient = set(_DICE20_SAVE_PROFICIENCIES.get(str(class_id or "").casefold(), set()))
    proficient.update(_dice20_extra_save_abilities(extra_saves))
    labels = {
        "strength": "СИЛ", "dexterity": "ЛОВ", "constitution": "ТЕЛ",
        "intelligence": "ИНТ", "wisdom": "МДР", "charisma": "ХАР",
    }
    return {
        labels[key]: f"{ability_modifiers[key] + (proficiency if key in proficient else 0):+d}"
        for key in labels
    }


def normalize_dice20_export(payload: object) -> dict[str, Any]:
    """Normalize a Dice20 v1 character export while retaining its full source JSON."""
    if not isinstance(payload, dict) or payload.get("version") != 1:
        raise ValueError("Ожидается JSON-экспорт Dice20 версии 1.")
    source = payload.get("character")
    if not isinstance(source, dict):
        raise ValueError("В JSON нет объекта character.")
    name = _dice20_name(source.get("name"))
    if not name or len(name) > 100:
        raise ValueError("В экспорте Dice20 не найдено корректное имя персонажа.")
    level = _dice20_int(source.get("level"))
    if level is None or not 1 <= level <= 20:
        raise ValueError("Уровень персонажа в Dice20 должен быть от 1 до 20.")

    ability_raw = source.get("abilityScores")
    if not isinstance(ability_raw, dict):
        raise ValueError("В экспорте Dice20 не найдены характеристики abilityScores.")
    ability_keys = {
        "strength": "strength", "dexterity": "dexterity",
        "constitution": "constitution", "intelligence": "intelligence",
        "wisdom": "wisdom", "charisma": "charisma",
    }
    ability_scores: dict[str, int] = {}
    ability_modifiers: dict[str, int] = {}
    for key in ability_keys:
        score = _dice20_int(ability_raw.get(key))
        if score is None or not 1 <= score <= 30:
            raise ValueError(f"В экспорте Dice20 отсутствует корректная характеристика {key}.")
        ability_scores[key] = score
        ability_modifiers[key] = (score - 10) // 2

    runtime = source.get("runtimeState") if isinstance(source.get("runtimeState"), dict) else {}
    race = _dice20_name(source.get("race"), "Раса не указана")
    char_class = _dice20_name(source.get("class"), "Класс не указан")
    subclass = _dice20_name(source.get("subclass"))
    background = _dice20_name(source.get("background"), "Предыстория не указана")
    class_id = _dice20_name(source.get("class"), "").casefold()
    if isinstance(source.get("class"), dict):
        class_id = str(source["class"].get("id") or "").casefold()
    class_data = source.get("class") if isinstance(source.get("class"), dict) else {}
    hit_die_size = _dice20_hit_die_size(class_id, char_class, class_data)
    hit_dice = f"{level}d{hit_die_size}" if hit_die_size else ""
    raw_hit_dice_used = runtime.get("hitDiceUsedPerClass")
    hit_dice_used = {
        str(key): max(0, _dice20_int(value, 0) or 0)
        for key, value in raw_hit_dice_used.items()
    } if isinstance(raw_hit_dice_used, dict) else {}

    proficiency = _dice20_int(source.get("proficiencyBonusOverride"))
    if proficiency is None:
        proficiency = 2 + (level - 1) // 4

    def proficiency_names(field: str) -> set[str]:
        return {value.casefold() for value in _dice20_names(source.get(field))}

    proficient_skills = (
        proficiency_names("skills")
        | proficiency_names("raceBonusSkills")
        | proficiency_names("backgroundSkills")
        | proficiency_names("extraSkills")
        | proficiency_names("expertise")
    )
    expertise = proficiency_names("expertise")
    extra_skills = _dice20_names(runtime.get("extraSkills"))
    proficient_skills.update(value.casefold() for value in extra_skills)
    skills = []
    skill_values: dict[str, str] = {}
    for skill, ability in _DICE20_SKILL_ABILITIES.items():
        prof = skill.casefold() in proficient_skills
        expert = skill.casefold() in expertise
        bonus = ability_modifiers[ability] + (proficiency * (2 if expert else 1) if prof else 0)
        skills.append({
            "name": skill,
            "ability": ability,
            "bonus": bonus,
            "proficient": prof,
            "expertise": expert,
        })
        if prof:
            skill_values[skill] = f"{bonus:+d}"

    saving_throws = _dice20_saving_throw_bonuses(
        ability_modifiers, proficiency, class_id, runtime.get("extraSavingThrows")
    )

    attacks = []
    combat_weapons = source.get("combatWeapons") if isinstance(source.get("combatWeapons"), list) else []
    for weapon in combat_weapons[:40]:
        if not isinstance(weapon, dict):
            continue
        weapon_name = _dice20_name(weapon.get("name"))
        if not weapon_name:
            continue
        ability = str(weapon.get("ability") or "strength").casefold()
        if ability not in ability_modifiers:
            ability = "strength"
        prof = bool(weapon.get("proficient"))
        attack_adjustment = _dice20_int(weapon.get("attackBonus"), 0) or 0
        attack_bonus = ability_modifiers[ability] + (proficiency if prof else 0) + attack_adjustment
        damage_dice = str(weapon.get("damageDice") or "").strip()
        damage_adjustment = _dice20_int(weapon.get("damageBonus"), 0) or 0
        damage = damage_dice
        if damage_adjustment:
            damage += f"{damage_adjustment:+d}"
        attacks.append({
            "name": weapon_name,
            "attack_bonus": attack_bonus,
            "damage": damage,
            "damage_type": str(weapon.get("damageType") or ""),
            "notes": str(weapon.get("properties") or ""),
            "ability": ability,
            "proficient": prof,
        })

    raw_features = source.get("resolvedFeatures") if isinstance(source.get("resolvedFeatures"), list) else []
    feature_details = []
    for item in raw_features[:160]:
        if not isinstance(item, dict):
            continue
        feature_level = _dice20_int(item.get("level"), 0) or 0
        if feature_level > level:
            continue
        feature_details.append({
            "id": str(item.get("id") or ""),
            "name": _dice20_name(item.get("name"), "Умение"),
            "level": feature_level,
            "source": str(item.get("source") or ""),
            "description": str(item.get("description") or ""),
            "resource": item.get("resource") if isinstance(item.get("resource"), dict) else None,
            "activation": _dice20_names(item.get("activation")),
        })

    runtime_used = runtime.get("usedResources") if isinstance(runtime.get("usedResources"), dict) else {}
    overrides = runtime.get("classResourceOverrides") if isinstance(runtime.get("classResourceOverrides"), dict) else {}
    resource_max: dict[str, int] = {}
    restore_on: dict[str, str] = {}
    for resource_name, config in overrides.items():
        if isinstance(config, dict):
            maximum = _dice20_int(config.get("max"))
            if maximum is not None:
                resource_max[str(resource_name)] = maximum
            if config.get("restoreOn"):
                restore_on[str(resource_name)] = str(config["restoreOn"])

    subclass_data = source.get("subclass") if isinstance(source.get("subclass"), dict) else {}
    for level_item in subclass_data.get("levels", []) if isinstance(subclass_data.get("levels"), list) else []:
        if not isinstance(level_item, dict) or (_dice20_int(level_item.get("level"), 99) or 99) > level:
            continue
        for effect in level_item.get("effects", []) if isinstance(level_item.get("effects"), list) else []:
            counter = effect.get("value", {}).get("counter") if isinstance(effect, dict) and isinstance(effect.get("value"), dict) else None
            if not isinstance(counter, dict):
                continue
            counter_name = str(counter.get("name") or "")
            maximum_data = counter.get("max") if isinstance(counter.get("max"), dict) else {}
            by_level = maximum_data.get("byLevel") if isinstance(maximum_data.get("byLevel"), dict) else {}
            eligible = [
                (_dice20_int(key, 0) or 0, _dice20_int(value))
                for key, value in by_level.items()
            ]
            eligible = [(at_level, amount) for at_level, amount in eligible if amount is not None and at_level <= level]
            if counter_name and eligible:
                resource_max[counter_name] = max(eligible)[1]
                if counter.get("restoreOn"):
                    restore_on[counter_name] = str(counter["restoreOn"])

    for feature in feature_details:
        resource = feature.get("resource") or {}
        resource_name = str(resource.get("name") or "")
        if feature["name"].casefold() == "всплеск действий":
            resource_max.setdefault("Всплеск действий", 1)
            restore_on.setdefault("Всплеск действий", "short")
        if resource_name and isinstance(resource.get("numericMax"), dict):
            by_level = resource["numericMax"]
            eligible = [
                (_dice20_int(k, 0) or 0, _dice20_int(v))
                for k, v in by_level.items()
            ]
            eligible = [(at_level, amount) for at_level, amount in eligible if amount is not None and at_level <= level]
            if eligible:
                resource_max[resource_name] = max(eligible)[1]
                if resource.get("restoreOn"):
                    restore_on[resource_name] = str(resource["restoreOn"])

    resources = []
    resource_names = list(dict.fromkeys(
        [str(k) for k in runtime_used]
        + [str(k) for k in resource_max]
    ))
    for resource_name in resource_names:
        used = max(0, _dice20_int(runtime_used.get(resource_name), 0) or 0)
        maximum = resource_max.get(resource_name)
        current = max(0, maximum - used) if maximum is not None else None
        resources.append({
            "name": resource_name,
            "current": current,
            "max": maximum,
            "used": used,
            "restore_on": restore_on.get(resource_name, ""),
            "display_as": "pool" if "Кости" in resource_name else "pips",
        })

    # Extra Attack is a passive action count, not a consumable resource.
    has_extra_attack = any(feature["name"].casefold() == "дополнительная атака" for feature in feature_details)
    if has_extra_attack:
        resources.append({
            "name": "Дополнительные атаки",
            "current": 2 if level >= 5 else 1,
            "max": 2 if level >= 5 else 1,
            "used": 0,
            "restore_on": "",
            "display_as": "attacks",
        })

    inventory = source.get("inventory") if isinstance(source.get("inventory"), list) else []
    inventory_items = []
    for item in inventory[:300]:
        if not isinstance(item, dict):
            continue
        item_name = _dice20_name(item.get("name"))
        if not item_name:
            continue
        inventory_items.append({
            "id": str(item.get("id") or ""),
            "name": item_name,
            "category": str(item.get("category") or "other"),
            "quantity": max(1, _dice20_int(item.get("quantity"), 1) or 1),
            "equipped": bool(item.get("equipped")),
            "weight": _dice20_int(item.get("weight")),
            "cost": str(item.get("cost") or ""),
            "damage": str(item.get("damage") or ""),
            "damage_type": str(item.get("damageType") or ""),
            "ac_value": _dice20_int(item.get("acValue")),
            "properties": _dice20_names(item.get("properties")),
        })

    languages = [
        _dice20_name(item)
        for item in (source.get("languages") if isinstance(source.get("languages"), list) else [])
        if _dice20_name(item)
    ]
    creatures = []
    for item in source.get("creatures", []) if isinstance(source.get("creatures"), list) else []:
        if not isinstance(item, dict):
            continue
        creatures.append({
            "name": _dice20_name(item.get("name"), "Существо"),
            "kind": str(item.get("kind") or ""),
            "active": bool(item.get("active")),
            "current_hp": _dice20_int(item.get("currentHP"), _dice20_int(item.get("tempHP"), 0)),
            "profile": item.get("profile") if isinstance(item.get("profile"), dict) else {},
        })

    spells: list[str] = []
    for spell_field in ("knownSpells", "preparedSpells"):
        raw_spells = source.get(spell_field)
        if isinstance(raw_spells, dict):
            for key, value in raw_spells.items():
                if isinstance(value, list):
                    for spell in value:
                        spell_name = _dice20_name(spell)
                        if spell_name and spell_name not in spells:
                            spells.append(spell_name)
                elif isinstance(value, dict):
                    spell_name = _dice20_name(value)
                    if spell_name and spell_name not in spells:
                        spells.append(spell_name)
                elif isinstance(value, str) and value.strip() and value not in spells:
                    spells.append(value.strip())
        elif isinstance(raw_spells, list):
            for spell in raw_spells:
                spell_name = _dice20_name(spell)
                if spell_name and spell_name not in spells:
                    spells.append(spell_name)

    # Structured spell entries (when the export carries them) let VK combat
    # synthesize real spells for homebrew/imported spells outside the
    # engine catalog; plain name lists stay name-only.
    spell_details: list[dict[str, Any]] = []
    _seen_spell_details: set[str] = set()

    def _consider_spell_detail(entry: object) -> None:
        if not isinstance(entry, dict):
            return
        detail_name = _dice20_name(entry)
        if not detail_name or detail_name in _seen_spell_details:
            return
        _seen_spell_details.add(detail_name)
        spell_details.append({
            "name": detail_name,
            "level": _dice20_int(entry.get("level"), 0) or 0,
            "damage_dice": str(entry.get("damageDice") or entry.get("damage") or entry.get("dice") or ""),
            "damage_type": str(entry.get("damageType") or entry.get("damage_type") or ""),
            "healing_dice": str(entry.get("healingDice") or entry.get("healing") or ""),
            "saving_throw": str(entry.get("savingThrow") or entry.get("save") or ""),
            "spell_range": entry.get("range"),
            "ritual": bool(entry.get("ritual")),
            "description": str(entry.get("description") or ""),
        })

    for _spell_field in ("knownSpells", "preparedSpells"):
        _raw = source.get(_spell_field)
        if isinstance(_raw, dict):
            for _value in _raw.values():
                if isinstance(_value, list):
                    for _entry in _value:
                        _consider_spell_detail(_entry)
                else:
                    _consider_spell_detail(_value)
        elif isinstance(_raw, list):
            for _entry in _raw:
                _consider_spell_detail(_entry)

    currency = source.get("currency") if isinstance(source.get("currency"), dict) else {}
    biography = str(source.get("biography") or "")
    alignment_match = re.search(
        r"(?im)^#{0,6}\s*мировоззрение\s*\n+([^\n#]+)",
        biography,
    )
    alignment = alignment_match.group(1).strip() if alignment_match else ""
    portrait_url = str(source.get("portraitUrl") or "").strip()
    parsed_portrait = urlparse(portrait_url)
    if parsed_portrait.scheme != "https" or parsed_portrait.hostname != "dice20.org":
        portrait_url = ""

    current_hp = _dice20_int(runtime.get("currentHP"))
    maximum_hp = _dice20_int(runtime.get("maxHP"))
    armor_class = _dice20_int(runtime.get("ac"))
    if armor_class is None:
        armor_class = _dice20_int(source.get("acOverride"))
    speed = _dice20_int(runtime.get("speed"))
    if speed is None:
        speed = _dice20_int(source.get("speedOverride"))
    initiative = _dice20_int(source.get("initiativeOverride"))
    if initiative is None:
        initiative = ability_modifiers["dexterity"]

    passive_perception = 10 + next(
        item["bonus"] for item in skills if item["name"] == "Восприятие"
    )
    feat_names = [
        item["name"] for item in feature_details
        if item["source"].casefold() == "черта"
    ]
    racial_features = [
        f"{item['name']} — {item['description']}".strip(" —")
        for item in feature_details
        if item["id"].startswith("custom-race") or item["source"].casefold() == race.casefold()
    ]
    class_features = [
        f"{item['name']} — {item['description']}".strip(" —")
        for item in feature_details
        if item not in [] and item not in []
        and item["source"].casefold() not in {"черта", race.casefold()}
        and not item["id"].startswith("custom-race")
    ]

    return {
        "name": name,
        "race": race,
        "class": char_class,
        "class_id": class_id,
        "subclass": subclass,
        "background": background,
        "level": level,
        "ruleset": str(source.get("ruleset") or "2024"),
        "experience": _dice20_int(source.get("experience")),
        "ability_scores": ability_scores,
        "ability_modifiers": ability_modifiers,
        "proficiency_bonus": proficiency,
        "passive_perception": passive_perception,
        "hit_dice": hit_dice,
        "hit_die_size": hit_die_size,
        "hit_dice_used": hit_dice_used,
        "initiative": initiative,
        "speed": speed,
        "current_hp": current_hp,
        "max_hp": maximum_hp,
        "temp_hp": _dice20_int(runtime.get("tempHP"), 0) or 0,
        "armor_class": armor_class,
        "skills": skills,
        "skill_proficiencies": sorted(proficient_skills),
        "expertise": sorted(expertise),
        "saving_throws": saving_throws,
        "attacks": attacks,
        "inventory": inventory_items,
        "equipment_lines": [
            item["name"] + (f" ×{item['quantity']}" if item["quantity"] > 1 else "")
            + (" · надето" if item["equipped"] else "")
            + (f" · {item['damage']}" if item["damage"] else "")
            for item in inventory_items
        ],
        "languages": languages,
        "currency": {
            "gold": _dice20_int(currency.get("gold"), 0) or 0,
            "silver": _dice20_int(currency.get("silver"), 0) or 0,
            "copper": _dice20_int(currency.get("copper"), 0) or 0,
            "platinum": _dice20_int(currency.get("platinum"), 0) or 0,
        },
        "resources": resources,
        "features": class_features,
        "racial_traits": racial_features,
        "feats": feat_names,
        "feature_details": feature_details,
        "spells": spells,
        "spell_details": spell_details,
        "creatures": creatures,
        "portrait_url": portrait_url,
        "portrait_crop": source.get("portraitCrop") if isinstance(source.get("portraitCrop"), dict) else None,
        "alignment": alignment,
        "biography": biography,
        "notes": str(source.get("notes") or ""),
        "spell_slots": runtime.get("spellSlots") if isinstance(runtime.get("spellSlots"), list) else [],
        "used_slots": runtime.get("usedSlots") if isinstance(runtime.get("usedSlots"), list) else [],
        "hit_dice_used": runtime.get("hitDiceUsedPerClass") if isinstance(runtime.get("hitDiceUsedPerClass"), dict) else {},
        "death_saves": runtime.get("deathSaves") if isinstance(runtime.get("deathSaves"), dict) else {},
        "weapon_masteries": _dice20_names(source.get("weaponMasteries")),
        "has_shield": bool(source.get("hasShield")),
        "level_history": payload.get("levelHistory") if isinstance(payload.get("levelHistory"), list) else [],
    }




def _refresh_dice20_derived_fields(data: dict[str, Any]) -> None:
    """Recalculate dependent bonuses if an imported Dice20 sheet is edited locally."""
    sheet = data.get("dice20_sheet")
    export = data.get("dice20_export")
    if not isinstance(sheet, dict) or not isinstance(export, dict):
        return
    source = export.get("character") if isinstance(export.get("character"), dict) else {}
    ability_keys = ("strength", "dexterity", "constitution", "intelligence", "wisdom", "charisma")
    scores = {
        key: _dice20_int(data.get(key), sheet.get("ability_scores", {}).get(key, 10)) or 10
        for key in ability_keys
    }
    modifiers = {key: (score - 10) // 2 for key, score in scores.items()}
    level = _dice20_int(data.get("level"), sheet.get("level", 1)) or 1
    override = _dice20_int(source.get("proficiencyBonusOverride"))
    proficiency = override if override is not None else 2 + (level - 1) // 4
    sheet["ability_scores"] = scores
    sheet["ability_modifiers"] = modifiers
    sheet["proficiency_bonus"] = proficiency
    sheet["level"] = level

    for skill in sheet.get("skills", []):
        if not isinstance(skill, dict):
            continue
        ability = skill.get("ability")
        if ability not in modifiers:
            continue
        proficient = bool(skill.get("proficient"))
        expertise = bool(skill.get("expertise"))
        skill["bonus"] = modifiers[ability] + (
            proficiency * (2 if expertise else 1) if proficient else 0
        )
    data["skills"] = {
        item["name"]: f"{int(item['bonus']):+d}"
        for item in sheet.get("skills", [])
        if isinstance(item, dict) and item.get("name") and item.get("bonus") is not None
    }

    class_id = str(sheet.get("class_id") or "").casefold()
    runtime = source.get("runtimeState") if isinstance(source.get("runtimeState"), dict) else {}
    saves = _dice20_saving_throw_bonuses(
        modifiers, proficiency, class_id, runtime.get("extraSavingThrows")
    )
    data["saving_throws"] = saves
    sheet["saving_throws"] = saves

    raw_weapons = source.get("combatWeapons") if isinstance(source.get("combatWeapons"), list) else []
    weapon_adjustments = {
        str(item.get("name") or ""): item
        for item in raw_weapons if isinstance(item, dict)
    }
    for attack in sheet.get("attacks", []):
        if not isinstance(attack, dict):
            continue
        raw_weapon = weapon_adjustments.get(str(attack.get("name") or ""), {})
        ability = str(raw_weapon.get("ability") or attack.get("ability") or "strength").casefold()
        if ability not in modifiers:
            ability = "strength"
        proficient = bool(raw_weapon.get("proficient", attack.get("proficient")))
        adjustment = _dice20_int(raw_weapon.get("attackBonus"), 0) or 0
        attack["attack_bonus"] = modifiers[ability] + (proficiency if proficient else 0) + adjustment
        attack["ability"] = ability
        attack["proficient"] = proficient
    data["attacks"] = sheet.get("attacks", [])

    initiative_override = _dice20_int(source.get("initiativeOverride"))
    initiative = initiative_override if initiative_override is not None else modifiers["dexterity"]
    data["initiative"] = f"{initiative:+d}"
    data["proficiency_bonus"] = f"+{proficiency}"
    perception = next(
        (int(item["bonus"]) for item in sheet.get("skills", [])
         if isinstance(item, dict) and item.get("name") == "Восприятие"),
        modifiers["wisdom"],
    )
    passive = 10 + perception
    data["passive_perception"] = str(passive)
    sheet["initiative"] = initiative
    sheet["passive_perception"] = passive

def import_dice20_character(character_id: int, payload: object) -> dict[str, Any]:
    """Merge a Dice20 JSON export into the selected existing VK character row."""
    normalized = normalize_dice20_export(payload)
    path = Path(characters.DB_PATH)
    if not path.exists():
        raise ValueError("Файл campaign.db не найден.")
    with sqlite3.connect(path) as db:
        row = db.execute(
            "SELECT vk_user_id, data FROM characters WHERE id=? AND active=1",
            (character_id,),
        ).fetchone()
        if row is None:
            raise ValueError("Выбранная карточка персонажа не найдена или архивирована.")
        vk_user_id, raw = row
        try:
            data = json.loads(raw)
        except (ValueError, TypeError) as exc:
            raise ValueError("Существующая карточка повреждена и не может быть обновлена.") from exc
        if not isinstance(data, dict):
            raise ValueError("Существующая карточка имеет неверный формат.")

        # Keep the original PDF fields, VK ownership and any notes unknown to Dice20.
        data.update({
            "name": normalized["name"],
            "race": normalized["race"],
            "class": normalized["class"],
            "subclass": normalized["subclass"],
            "background": normalized["background"],
            "alignment": normalized["alignment"],
            "level": str(normalized["level"]),
            "ruleset": normalized["ruleset"],
            "experience": str(normalized["experience"]) if normalized["experience"] is not None else data.get("experience", ""),
            "strength": str(normalized["ability_scores"]["strength"]),
            "dexterity": str(normalized["ability_scores"]["dexterity"]),
            "constitution": str(normalized["ability_scores"]["constitution"]),
            "intelligence": str(normalized["ability_scores"]["intelligence"]),
            "wisdom": str(normalized["ability_scores"]["wisdom"]),
            "charisma": str(normalized["ability_scores"]["charisma"]),
            "armor_class": str(normalized["armor_class"]) if normalized["armor_class"] is not None else data.get("armor_class", ""),
            "initiative": f"{normalized['initiative']:+d}" if normalized["initiative"] is not None else "",
            "speed": str(normalized["speed"]) if normalized["speed"] is not None else "",
            "proficiency_bonus": f"+{normalized['proficiency_bonus']}",
            "passive_perception": str(normalized["passive_perception"]),
            "hit_dice": normalized["hit_dice"],
            "skills": {item["name"]: f"{item['bonus']:+d}" for item in normalized["skills"]},
            "saving_throws": normalized["saving_throws"],
            "attacks": normalized["attacks"],
            "features": "\n".join(normalized["features"]),
            "racial_traits": "\n".join(normalized["racial_traits"]),
            "feats": "\n".join(normalized["feats"]),
            "equipment": "\n".join(normalized["equipment_lines"]),
            "languages": "\n".join(normalized["languages"]),
            "spells": normalized["spells"],
            "resources": normalized["resources"],
            "portrait_url": normalized["portrait_url"],
            "biography": normalized["biography"],
            "dice20_sheet": normalized,
            "dice20_export": payload,
        })
        if normalized["current_hp"] is not None:
            data["hp"] = str(normalized["current_hp"])
        if normalized["max_hp"] is not None:
            data["max_hp"] = str(normalized["max_hp"])
        state = data.get("game_state") if isinstance(data.get("game_state"), dict) else {}
        state = dict(state)
        if normalized["current_hp"] is not None:
            state["current_hp"] = normalized["current_hp"]
        if normalized["max_hp"] is not None:
            state["max_hp"] = normalized["max_hp"]
        state["temporary_hp"] = normalized["temp_hp"]
        state.pop("temp_hp", None)
        state["gold"] = normalized["currency"]["gold"]
        state["currency"] = normalized["currency"]
        state["resources"] = normalized["resources"]
        state["spell_slots"] = normalized["spell_slots"]
        state["used_slots"] = normalized["used_slots"]
        state["death_saves"] = normalized["death_saves"]
        state["hit_dice_used"] = normalized["hit_dice_used"]
        if not isinstance(state.get("extra_inventory"), list):
            state["extra_inventory"] = []
        data["game_state"] = state
        data["dice20_imported_at"] = str(payload.get("exportedAt") or "")
        # An explicit Dice20 re-import is a sheet sync: refresh runtime fields
        # in already-materialized campaign overlays too, otherwise those
        # campaigns would keep stale HP/gold/temp HP from the first seeding.
        _tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "campaign_character_states" in _tables:
            overlay_rows = db.execute(
                "SELECT campaign_id, state_json FROM campaign_character_states WHERE character_id=?",
                (character_id,),
            ).fetchall()
            for _campaign_id, _raw_state in overlay_rows:
                try:
                    _overlay = json.loads(_raw_state or "{}")
                except (TypeError, ValueError):
                    continue
                if not isinstance(_overlay, dict):
                    continue
                if normalized["current_hp"] is not None:
                    _overlay["current_hp"] = normalized["current_hp"]
                if normalized["max_hp"] is not None:
                    _overlay["max_hp"] = normalized["max_hp"]
                _overlay["temporary_hp"] = normalized["temp_hp"]
                _overlay.pop("temp_hp", None)
                _overlay["gold"] = normalized["currency"]["gold"]
                _overlay["currency"] = normalized["currency"]
                _overlay["resources"] = normalized["resources"]
                _overlay["spell_slots"] = normalized["spell_slots"]
                _overlay["used_slots"] = normalized["used_slots"]
                _overlay["death_saves"] = normalized["death_saves"]
                _overlay["hit_dice_used"] = normalized["hit_dice_used"]
                if normalized["armor_class"] is not None:
                    _overlay["armor_class"] = normalized["armor_class"]
                _overlay["level"] = normalized["level"]
                if normalized["experience"] is not None:
                    _overlay["experience"] = normalized["experience"]
                db.execute(
                    "UPDATE campaign_character_states SET state_json=?, updated_at=CURRENT_TIMESTAMP "
                    "WHERE campaign_id=? AND character_id=?",
                    (json.dumps(_overlay, ensure_ascii=False), _campaign_id, character_id),
                )
        db.execute(
            "UPDATE characters SET name=?, data=? WHERE id=? AND vk_user_id=?",
            (
                normalized["name"],
                json.dumps(data, ensure_ascii=False),
                character_id,
                vk_user_id,
            ),
        )
        db.commit()

    return {
        "id": character_id,
        "vk_user_id": vk_user_id,
        "name": normalized["name"],
        "level": normalized["level"],
        "class": normalized["class"],
        "race": normalized["race"],
        "inventory_count": len(normalized["inventory"]),
        "feature_count": len(normalized["feature_details"]),
        "resources_count": len(normalized["resources"]),
        "preserved_pdf_fields": True,
    }

def _try_int(value: object) -> int:
    try:
        match = re.search(r"[+-]?\d+", str(value))
        return int(match.group(0)) if match else 0
    except (ValueError, TypeError):
        return 0


def update_player_character(character_id: int, payload: dict[str, Any]) -> None:
    path = Path(characters.DB_PATH)
    if not path.exists():
        raise ValueError("Файл campaign.db не найден.")
    with sqlite3.connect(path) as db:
        row = db.execute(
            "SELECT vk_user_id, data FROM characters WHERE id=? AND active=1",
            (character_id,),
        ).fetchone()
        if row is None:
            raise ValueError("Персонаж не найден или архивирован.")
        vk_user_id, raw = row
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise ValueError("Данные персонажа повреждены и не могут быть изменены.") from exc

        ability_names = {
            "STR": "strength", "DEX": "dexterity", "CON": "constitution",
            "INT": "intelligence", "WIS": "wisdom", "CHA": "charisma",
        }
        scores_raw = payload.get("ability_scores") or {}
        for code, key in ability_names.items():
            data[key] = str(_int_value(scores_raw.get(code, data.get(key, 10)), key, 1, 30))

        maximum = _int_value(
            payload.get("max_hp", (data.get("game_state") or {}).get("max_hp") or data.get("max_hp") or 1),
            "Максимум HP", 1, 9999,
        )
        current_state = data.get("game_state") if isinstance(data.get("game_state"), dict) else {}
        current = _int_value(
            payload.get("hp", current_state.get("current_hp", data.get("hp") or maximum)),
            "Текущие HP", 0, maximum,
        )
        ac = _int_value(payload.get("ac", data.get("armor_class") or 10), "КД", 1, 40)
        level = _int_value(payload.get("level", data.get("level") or 1), "Уровень", 1, 20)
        data["name"] = str(payload.get("name") or data.get("name") or "").strip()[:100]
        if not data["name"]:
            raise ValueError("Имя персонажа не может быть пустым.")
        data["class"] = str(payload.get("char_class") or data.get("class") or "").strip()[:100]
        data["race"] = str(payload.get("race") or data.get("race") or "").strip()[:100]
        data["level"] = str(level)
        data["armor_class"] = str(ac)
        data["hp"] = str(current)
        data["max_hp"] = str(maximum)
        state = dict(current_state)
        state["current_hp"] = current
        state["max_hp"] = maximum
        data["game_state"] = state
        _refresh_dice20_derived_fields(data)
        if "initiative" in payload and str(payload.get("initiative") or "").strip() != "":
            init_bonus = _int_value(payload.get("initiative"), "Инициатива", -20, 20)
            data["initiative"] = f"{init_bonus:+d}"
            if isinstance(data.get("dice20_sheet"), dict):
                data["dice20_sheet"]["initiative"] = init_bonus
        fields = data.get("fields")
        if isinstance(fields, dict):
            fields["text_6agjh"] = str(ac)
            if isinstance(data.get("initiative"), str) and data["initiative"]:
                fields["text_13wrft"] = data["initiative"]
        db.execute(
            "UPDATE characters SET name=?, data=? WHERE id=? AND vk_user_id=?",
            (data["name"], json.dumps(data, ensure_ascii=False), character_id, vk_user_id),
        )
        db.commit()


def _portrait_path(character_id: int) -> Path:
    if character_id < 1:
        raise ValueError("Неверный ID персонажа.")
    return PORTRAITS_DIR / f"{character_id}.webp"


def save_character_portrait(character_id: int, raw: bytes) -> dict[str, Any]:
    """Validate, normalize and persist a character portrait as a bounded WebP."""
    if not raw:
        raise ValueError("Файл изображения пуст.")
    if len(raw) > MAX_PORTRAIT_UPLOAD_BYTES:
        raise ValueError("Изображение слишком большое (максимум 8 МБ).")
    if get_player_character_detail(character_id) is None:
        raise ValueError("Персонаж не найден или архивирован.")
    try:
        with Image.open(BytesIO(raw)) as source:
            if source.format not in {"JPEG", "PNG", "WEBP"}:
                raise ValueError("Поддерживаются только изображения JPG, PNG и WebP.")
            width, height = source.size
            if width < 1 or height < 1 or width * height > MAX_PORTRAIT_PIXELS:
                raise ValueError("Слишком большое разрешение изображения.")
            source.verify()
        with Image.open(BytesIO(raw)) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
            PORTRAITS_DIR.mkdir(parents=True, exist_ok=True)
            destination = _portrait_path(character_id)
            temporary = destination.with_suffix(".tmp")
            image.save(temporary, format="WEBP", quality=86, method=6)
            temporary.replace(destination)
    except Image.DecompressionBombError as exc:
        raise ValueError("Изображение имеет опасно большое разрешение.") from exc
    except UnidentifiedImageError as exc:
        raise ValueError("Файл не распознан как изображение.") from exc
    except OSError as exc:
        raise ValueError("Не удалось прочитать изображение. Проверь файл.") from exc

    with sqlite3.connect(characters.DB_PATH) as db:
        row = db.execute(
            "SELECT data FROM characters WHERE id=? AND active=1", (character_id,)
        ).fetchone()
        if row is None:
            _portrait_path(character_id).unlink(missing_ok=True)
            raise ValueError("Персонаж не найден или архивирован.")
        try:
            data = json.loads(row[0])
        except (ValueError, TypeError) as exc:
            raise ValueError("Данные персонажа повреждены.") from exc
        if not isinstance(data, dict):
            raise ValueError("Данные персонажа имеют неверный формат.")
        data["portrait_url"] = f"/portraits/{character_id}"
        db.execute(
            "UPDATE characters SET data=? WHERE id=?",
            (json.dumps(data, ensure_ascii=False), character_id),
        )
        db.commit()
    return {"ok": True, "portrait_url": f"/portraits/{character_id}"}


def remove_character_portrait(character_id: int) -> None:
    with sqlite3.connect(characters.DB_PATH) as db:
        row = db.execute(
            "SELECT data FROM characters WHERE id=? AND active=1", (character_id,)
        ).fetchone()
        if row is None:
            raise ValueError("Персонаж не найден или архивирован.")
        try:
            data = json.loads(row[0])
        except (ValueError, TypeError) as exc:
            raise ValueError("Данные персонажа повреждены.") from exc
        if not isinstance(data, dict):
            raise ValueError("Данные персонажа имеют неверный формат.")
        if str(data.get("portrait_url") or "").startswith("/portraits/"):
            data.pop("portrait_url", None)
            db.execute(
                "UPDATE characters SET data=? WHERE id=?",
                (json.dumps(data, ensure_ascii=False), character_id),
            )
            db.commit()
    _portrait_path(character_id).unlink(missing_ok=True)


def read_character_portrait(character_id: int) -> bytes | None:
    path = _portrait_path(character_id)
    if not path.is_file():
        return None
    return path.read_bytes()


def _extract_docx_text(raw: bytes) -> str:
    with zipfile.ZipFile(BytesIO(raw)) as archive:
        xml = archive.read("word/document.xml")
    root = ET.fromstring(xml)
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    paragraphs = []
    for paragraph in root.findall(".//w:p", ns):
        text = "".join(node.text or "" for node in paragraph.findall(".//w:t", ns))
        if text.strip():
            paragraphs.append(text)
    return "\n".join(paragraphs)


def extract_adventure_text(filename: str, raw: bytes) -> str:
    suffix = Path(filename).suffix.lower()
    if suffix in {".txt", ".md"}:
        text = raw.decode("utf-8-sig", "replace")
    elif suffix == ".docx":
        text = _extract_docx_text(raw)
    elif suffix == ".pdf":
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
        with fitz.open(stream=raw, filetype="pdf") as document:
            text = "\n\n".join(page.get_text() for page in document)
    else:
        raise ValueError("Формат файла не поддерживается. Используй PDF, DOCX, TXT или MD.")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) < 40:
        raise ValueError(
            "Не удалось извлечь достаточно текста. Возможно, PDF состоит из сканов без OCR."
        )
    return text


def _adventure_dir(adventure_id: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}", adventure_id):
        raise ValueError("Неверный ID приключения.")
    return ADVENTURES_DIR / adventure_id


def _read_adventure(adventure_id: str) -> dict[str, Any]:
    folder = _adventure_dir(adventure_id)
    path = folder / "source.json"
    if not path.exists():
        raise ValueError("Файл приключения не найден.")
    data = json.loads(path.read_text(encoding="utf-8"))
    return data


def list_adventures() -> list[dict[str, Any]]:
    if not ADVENTURES_DIR.exists():
        return []
    items = []
    for path in ADVENTURES_DIR.glob("*/source.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            items.append({
                "id": path.parent.name,
                "filename": data.get("filename", path.parent.name),
                "characters_count": len(data.get("text", "")),
                "has_draft": (path.parent / "draft.json").exists(),
            })
        except (OSError, ValueError):
            continue
    return sorted(items, key=lambda x: x["filename"].lower())


def _split_adventure_text(text: str, max_chars: int = 6000) -> list[str]:
    """Split text into bounded chunks without dropping any non-newline characters."""
    if max_chars < 1:
        raise ValueError("max_chars must be positive")

    chunks: list[str] = []
    current: list[str] = []
    current_size = 0

    def flush() -> None:
        nonlocal current, current_size
        if current:
            # Do not strip: leading/trailing spaces may be meaningful source text.
            chunk = "\n".join(current)
            if chunk:
                chunks.append(chunk)
        current = []
        current_size = 0

    for raw_line in text.split("\n"):
        # Empty lines carry no non-newline content. Preserve all spaces on
        # non-empty lines and avoid sentence splitting, which can eat whitespace.
        if not raw_line.strip():
            continue

        pieces = (
            [raw_line[i:i + max_chars] for i in range(0, len(raw_line), max_chars)]
            if len(raw_line) > max_chars
            else [raw_line]
        )
        for piece in pieces:
            separator_size = 1 if current else 0
            if current and current_size + separator_size + len(piece) > max_chars:
                flush()
                separator_size = 0
            current.append(piece)
            current_size += separator_size + len(piece)

    flush()
    return chunks

def parse_adventure(adventure_id: str) -> dict[str, Any]:
    source = _read_adventure(adventure_id)
    text = str(source.get("text") or "").strip()
    if not text:
        raise ValueError("В документе нет текста для анализа.")
    if len(text) > MAX_ADVENTURE_TEXT_CHARS:
        raise ValueError(
            f"Документ слишком большой для безопасного импорта ({len(text)} символов; "
            f"максимум {MAX_ADVENTURE_TEXT_CHARS}). Раздели его на несколько файлов."
        )

    chunks = _split_adventure_text(text)
    if not chunks:
        raise ValueError("Не удалось выделить текстовые фрагменты для анализа.")

    system = (
        "Ты — аналитик приключений Dungeons & Dragons. Извлекай только факты, "
        "которые прямо присутствуют в переданном фрагменте. Не додумывай имена, "
        "связи, характеристики, HP, КД, классы или способности. Неизвестные значения "
        "указывай как null, неизвестные списки — как []. Не создавай NPC из примеров, "
        "оглавлений и служебных инструкций. Отвечай только валидным JSON-объектом."
    )
    schema = {
        "name": "Название кампании или приключения, если оно явно указано",
        "summary": "Краткая завязка, только если она есть в этом фрагменте",
        "starting_location": "Стартовая локация или null",
        "locations": [{
            "name": "Название локации",
            "description": "Описание",
            "arrival_hook": "Вступление или пустая строка",
            "connections": [],
            "npcs_present": [],
            "items_available": [],
        }],
        "npcs": [{
            "name": "Имя NPC или противника",
            "category": "npc или enemy",
            "race": None,
            "class": None,
            "level": None,
            "ability_scores": {"STR": None, "DEX": None, "CON": None, "INT": None, "WIS": None, "CHA": None},
            "hp": None,
            "max_hp": None,
            "ac": None,
            "disposition": "neutral или hostile",
            "description": "",
            "personality": "",
            "location_name": None,
            "aliases": [],
            "secrets": [],
            "knowledge": [],
            "stat_block": None,
            "review_notes": [],
        }],
        "review_notes": [],
    }

    client = AIClient()

    def parse_chunk(fragment: str, label: str) -> dict[str, Any]:
        messages = [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": (
                    f"Извлеки сущности только из фрагмента {label}. Это часть одного "
                    "большого документа. Не пытайся пересказывать весь документ. "
                    "Верни все явно описанные в этом фрагменте локации, NPC и противников. "
                    "Если сущностей нет, верни пустые массивы. Не дублируй одну сущность "
                    "под разными именами без прямого указания источника. "
                    "Статы и stat_block заполняй только при наличии конкретных данных.\n"
                    "ФОРМА JSON:\n" + json.dumps(schema, ensure_ascii=False) +
                    "\n\nФРАГМЕНТ ДОКУМЕНТА:\n" + fragment
                ),
            },
        ]
        try:
            return client.chat_json(
                "",
                messages,
                temperature=0.1,
                num_predict=4096,
                num_ctx=16384,
                timeout=AIClient.THINKING_TIMEOUT,
            )
        except LLMParseError as exc:
            # A truncated/malformed answer is retried against smaller source pieces,
            # rather than discarding the entire campaign import.
            if len(fragment) <= 1200:
                raise ValueError(
                    f"Не удалось разобрать фрагмент {label} даже после уменьшения "
                    f"размера запроса. Последняя ошибка модели: {exc}"
                ) from exc
            smaller = _split_adventure_text(fragment, max_chars=max(600, len(fragment) // 2))
            if len(smaller) <= 1:
                midpoint = len(fragment) // 2
                smaller = [fragment[:midpoint], fragment[midpoint:]]
            combined: dict[str, Any] = {
                "name": "", "summary": "", "starting_location": None,
                "locations": [], "npcs": [], "review_notes": [],
            }
            for index, part in enumerate(smaller, start=1):
                child = parse_chunk(part, f"{label}.{index}")
                for key in ("name", "summary", "starting_location"):
                    if not combined[key] and child.get(key):
                        combined[key] = child[key]
                for key in ("locations", "npcs", "review_notes"):
                    values = child.get(key)
                    if isinstance(values, list):
                        combined[key].extend(values)
            return combined

    draft: dict[str, Any] = {
        "name": Path(str(source.get("filename") or "Приключение")).stem[:160] or "Приключение",
        "summary": "",
        "starting_location": None,
        "locations": [],
        "npcs": [],
        "review_notes": [],
    }
    seen_locations: set[str] = set()
    seen_npcs: set[str] = set()

    for index, fragment in enumerate(chunks, start=1):
        parsed = parse_chunk(fragment, f"{index}/{len(chunks)}")
        if index == 1:
            if str(parsed.get("name") or "").strip():
                draft["name"] = str(parsed["name"]).strip()[:160]
            draft["summary"] = str(parsed.get("summary") or "").strip()[:5000]
            draft["starting_location"] = parsed.get("starting_location")
        notes = parsed.get("review_notes")
        if isinstance(notes, list):
            draft["review_notes"].extend(str(note) for note in notes if str(note).strip())
        locations = parsed.get("locations")
        if isinstance(locations, list):
            for item in locations:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "").strip()
                key = name.casefold()
                if not name or key in seen_locations:
                    continue
                item["name"] = name[:120]
                draft["locations"].append(item)
                seen_locations.add(key)
        npcs = parsed.get("npcs")
        if isinstance(npcs, list):
            for item in npcs:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "").strip()
                key = name.casefold()
                if not name or key in seen_npcs:
                    continue
                item["name"] = name[:100]
                draft["npcs"].append(item)
                seen_npcs.add(key)

    if not draft["locations"]:
        raise ValueError(
            "Модель не выделила ни одной локации. Проверь документ или попробуй другую модель."
        )
    if not isinstance(draft.get("starting_location"), str) or not draft["starting_location"].strip():
        draft["starting_location"] = draft["locations"][0]["name"]
    draft["review_notes"].append(
        f"Документ обработан частями: {len(chunks)} фрагментов, "
        f"{len(text)} символов. Повторяющиеся имена объединены."
    )

    folder = _adventure_dir(adventure_id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "draft.json").write_text(
        json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return draft


def export_campaign_package(
    campaign_id: str, *, include_history: bool = True, include_characters: bool = False
) -> dict[str, Any]:
    """Stage 6: portable campaign package (world+history; player state opt-in)."""
    from app.campaign_package import dump_campaign

    factory = get_session_factory(get_engine())
    return dump_campaign(
        str(campaign_id), factory, str(characters.DB_PATH),
        include_history=include_history, include_characters=include_characters,
    )


def import_campaign_package_endpoint(payload: dict[str, Any]) -> dict[str, Any]:
    """Stage 6: import a package as a new campaign (world-only sections)."""
    from app.campaign_package import import_package

    package = payload.get("package") if isinstance(payload.get("package"), dict) else payload
    factory = get_session_factory(get_engine())
    result = import_package(
        package, factory, str(characters.DB_PATH),
        name=str(payload.get("name") or "") or None,
    )
    peer_id = payload.get("peer_id")
    if peer_id not in (None, ""):
        binding = bind_campaign_to_peer(result["id"], peer_id)
        result["peer_id"] = binding["peer_id"]
    return result


def build_campaign_recap(campaign_id: str) -> dict[str, Any]:
    """Stage 6: deterministic recap for the panel (advances the watermark)."""
    from app import recap as recap_module

    current_location = None
    if _realmai_db_exists():
        factory = get_session_factory(get_engine())
        with factory() as db:
            row = db.get(CampaignRow, str(campaign_id))
            if row is None:
                raise ValueError("Кампания не найдена.")
            current_location = row.current_location
    return recap_module.build_recap(
        str(campaign_id), current_location=current_location,
    )


def generate_adventure_draft(payload: dict[str, Any]) -> dict[str, Any]:
    """Generate an adventure «под ключ» and store it like an uploaded file.

    Creates ``source.json`` + ``draft.json`` under a fresh adventure id so
    the existing preview/import flow (including stat-block editing) works
    unchanged. ``use_llm`` asks the configured model first and falls back
    to the deterministic generator on any failure.
    """
    theme = str(payload.get("theme") or payload.get("name") or "").strip()[:500]
    level = _try_int(payload.get("party_level")) or 1
    size = _try_int(payload.get("party_size")) or 3
    if bool(payload.get("use_llm")):
        draft = generate_adventure_with_llm(
            theme, party_level=level, party_size=size, client=AIClient()
        )
    else:
        draft = _generate_adventure_offline(
            theme, party_level=level, party_size=size,
            seed=theme or None, name=str(payload.get("name") or ""),
        )
    adventure_id = uuid.uuid4().hex
    folder = _adventure_dir(adventure_id)
    folder.mkdir(parents=True, exist_ok=True)
    source_text = (
        f"{draft.get('name', '')}\n\n{draft.get('summary', '')}\n\n"
        + "\n".join(
            f"{loc.get('name')}: {loc.get('description', '')}"
            for loc in draft.get("locations") or []
        )
    )
    (folder / "source.json").write_text(
        json.dumps(
            {"filename": f"{draft.get('name') or 'Приключение'}.generated", "text": source_text},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (folder / "draft.json").write_text(
        json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return {"id": adventure_id, "draft": draft}


def edit_adventure_stat_block(
    adventure_id: str, npc_name: object, edits: dict[str, Any] | None,
    replacement: Any = ...,
) -> dict[str, Any]:
    """Apply a structured stat-block edit to one NPC in a draft.

    ``edits`` merges into the current block; passing ``replacement``
    replaces it wholesale. Returns the validated block plus its panel form.
    Invalid edits raise ``ValueError`` naming the offending fields.
    """
    folder = _adventure_dir(adventure_id)
    draft_path = folder / "draft.json"
    if not draft_path.exists():
        raise ValueError("Сначала выполни разбор или генерацию приключения.")
    draft = json.loads(draft_path.read_text(encoding="utf-8"))
    target_name = str(npc_name or "").strip()
    npc = next(
        (n for n in draft.get("npcs") or []
         if isinstance(n, dict) and str(n.get("name") or "").casefold() == target_name.casefold()),
        None,
    )
    if npc is None:
        raise ValueError("NPC с таким именем в черновике не найден.")
    if replacement is not ...:
        result = validate_stat_block(replacement)
    else:
        result = apply_stat_block_edits(npc.get("stat_block"), edits or {})
    if not result["valid"]:
        details = "; ".join(
            f"{e['field']}: {e['message']}" for e in result["errors"][:5]
        )
        raise ValueError(f"Статблок NPC «{target_name}» не прошёл проверку: {details}")
    block = result["stat_block"]
    npc["stat_block"] = block
    if block.get("hit_points") is not None:
        npc["max_hp"] = block["hit_points"]
        if npc.get("hp") is None or int(npc.get("hp") or 0) > int(block["hit_points"]):
            npc["hp"] = block["hit_points"]
    if block.get("armor_class") is not None:
        npc["ac"] = block["armor_class"]
    draft_path.write_text(
        json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return {
        "ok": True,
        "npc_name": npc["name"],
        "stat_block": block,
        "form": stat_block_to_form(block),
    }


def generate_character_illustration(character_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    """Generate an illustration for a character and adopt it as the portrait."""
    detail = get_player_character_detail(character_id)
    if detail is None:
        raise ValueError("Персонаж не найден.")
    subject = ", ".join(str(part) for part in (
        detail.get("name"), detail.get("race"), detail.get("char_class"),
        f"уровень {detail.get('level')}" if detail.get("level") else "",
        detail.get("background"),
    ) if str(part or "").strip())
    from app.illustrations import illustration_available

    style = str(payload.get("style") or "portrait")[:60]
    meta = generate_illustration(
        subject, style=style, mood=str(payload.get("mood") or "")[:200],
        kind="portrait", seed=str(character_id),
    )
    raw = Path(meta["path"]).read_bytes()
    saved = save_character_portrait(character_id, raw)
    return {
        "ok": True,
        "portrait_url": saved["portrait_url"],
        "provider": meta["provider"],
        "prompt": meta["prompt"],
        "external_configured": illustration_available()["external_configured"],
    }


def bind_campaign_to_peer(campaign_id: str, peer_id: object) -> dict[str, Any]:
    """Bind a campaign to a VK conversation without mixing campaign memory.

    The currently active legacy peer memory is first copied to its old
    campaign. Campaign-owned dialogue and facts remain available when switching
    away and later returning. A running RealmVKService drops its cached session.
    """
    if not _realmai_db_exists():
        raise ValueError("База RealmAI ещё не создана.")
    peer = _int_value(peer_id, "VK peer_id", 1, 2_147_483_647)
    factory = get_session_factory(get_engine())
    with factory() as db:
        campaign = db.get(CampaignRow, str(campaign_id))
        if campaign is None:
            raise ValueError("Кампания не найдена.")
        if getattr(campaign, "status", "active") == "archived":
            raise ValueError("Нельзя активировать архивную кампанию.")

        # The admin panel may run in a separate process from the VK bot.
        # Inspect the currently bound campaign in SQLite as well as any cache.
        with characters.connect() as vk_db:
            binding_table = vk_db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='realm_vk_campaigns'"
            ).fetchone()
            current = (
                vk_db.execute(
                    "SELECT campaign_id FROM realm_vk_campaigns WHERE peer_id = ?",
                    (peer,),
                ).fetchone()
                if binding_table else None
            )
        if current and str(current[0]) != str(campaign_id):
            active_campaign = db.get(CampaignRow, str(current[0]))
            if active_campaign is not None and active_campaign.combat_state_json:
                from engine.combat import CombatState
                try:
                    active_state = CombatState.model_validate_json(
                        active_campaign.combat_state_json
                    )
                except Exception:
                    active_state = None
                if active_state is not None and active_state.is_active:
                    raise ValueError(
                        "Нельзя переключить кампанию во время активного боя. "
                        "Заверши бой командой /бой завершить и повтори переключение."
                    )

    from app import realm_service, vk_combat
    running_service = getattr(realm_service, "_service", None)
    if running_service is not None:
        running_service.assert_peer_can_rebind(peer)

    from app.campaign_memory import bind_peer_to_campaign
    previous_id, displaced_peer_id = bind_peer_to_campaign(
        peer, str(campaign_id), str(characters.DB_PATH)
    )
    changed = previous_id != str(campaign_id)

    if changed:
        vk_combat.clear_pending_for_peer(peer)
    if displaced_peer_id is not None:
        vk_combat.clear_pending_for_peer(int(displaced_peer_id))

    if running_service is not None:
        if changed:
            running_service.invalidate_peer_session(peer)
        if displaced_peer_id is not None:
            running_service.invalidate_peer_session(displaced_peer_id)

    return {
        "ok": True,
        "campaign_id": str(campaign_id),
        "campaign_name": campaign.name,
        "peer_id": peer,
        "context_reset": changed,
    }


def import_adventure(adventure_id: str, peer_id: object = None) -> dict[str, Any]:
    folder = _adventure_dir(adventure_id)
    draft_path = folder / "draft.json"
    if not draft_path.exists():
        raise ValueError("Сначала выполни разбор приключения.")
    draft = json.loads(draft_path.read_text(encoding="utf-8"))
    name = str(draft.get("name") or "").strip()[:160]
    if not name:
        raise ValueError("В черновике не указано название кампании.")
    raw_locations = draft.get("locations") or []
    raw_npcs = draft.get("npcs") or []
    if not raw_locations:
        raise ValueError("Нельзя импортировать кампанию без локаций.")

    campaign = Campaign(name=name, current_location=None)
    location_names = []
    seen_location_names = set()
    for item in raw_locations:
        location_name = str(item.get("name") or "").strip()[:120]
        if location_name and location_name not in seen_location_names:
            location_names.append(location_name)
            seen_location_names.add(location_name)
    starting_location = str(draft.get("starting_location") or "").strip()
    if starting_location not in location_names:
        starting_location = location_names[0]
    campaign.current_location = starting_location

    npc_objects = []
    raw_global_notes = draft.get("review_notes")
    import_warnings = [
        "Приключение: " + str(note)
        for note in raw_global_notes
        if str(note).strip()
    ] if isinstance(raw_global_notes, list) else []
    seen_npc_names = set()
    for item in raw_npcs:
        npc_name = str(item.get("name") or "").strip()[:100]
        if not npc_name:
            continue
        if npc_name.casefold() in seen_npc_names:
            import_warnings.append(f"{npc_name}: повторная запись NPC пропущена.")
            continue
        seen_npc_names.add(npc_name.casefold())
        raw_notes = item.get("review_notes")
        notes = [str(x) for x in raw_notes if str(x).strip()] if isinstance(raw_notes, list) else []
        raw_race = item.get("race")
        race_raw = str(raw_race or "Human").strip()
        if not raw_race:
            notes.append("Раса не указана; временно установлена Human.")
        try:
            race = Race(race_raw)
        except ValueError:
            race = Race.HUMAN
            notes.append(f"Раса «{race_raw}» не распознана движком; временно установлена Human.")
        class_raw = str(item.get("class") or "").strip()
        try:
            char_class = CharacterClass(class_raw) if class_raw else None
        except ValueError:
            char_class = None
            notes.append(f"Класс «{class_raw}» не распознан; проверь вручную.")
        raw_scores = item.get("ability_scores") if isinstance(item.get("ability_scores"), dict) else {}
        score_values = {}
        for key in ("STR", "DEX", "CON", "INT", "WIS", "CHA"):
            raw_value = raw_scores.get(key)
            if raw_value is None:
                score_values[key] = 10
                notes.append(f"Не распознана характеристика {key}; временно установлено 10.")
            else:
                try:
                    score_values[key] = _int_value(raw_value, key, 1, 30)
                except ValueError:
                    score_values[key] = 10
                    notes.append(f"Некорректная характеристика {key}; временно установлено 10.")
        scores = AbilityScores(**score_values)
        maximum_raw = item.get("max_hp")
        hp_raw = item.get("hp")
        if maximum_raw is None and hp_raw is None:
            notes.append("HP не распознаны; временно установлено 1/1.")
        try:
            maximum = _int_value(maximum_raw if maximum_raw is not None else (hp_raw or 1), "Максимум HP", 1, 9999)
        except ValueError:
            maximum = 1
            notes.append("Максимум HP не распознан; временно установлено 1.")
        try:
            hp = _int_value(hp_raw if hp_raw is not None else maximum, "Текущие HP", 0, maximum)
        except ValueError:
            hp = maximum
            notes.append("Текущие HP не распознаны; установлены равными максимуму.")
        try:
            ac_raw = item.get("ac")
            ac = _int_value(ac_raw if ac_raw is not None else 10, "КД", 0, 50)
            if ac_raw is None:
                notes.append("КД не распознан; временно установлено 10.")
        except ValueError:
            ac = 10
            notes.append("КД некорректен; временно установлено 10.")
        disposition_raw = str(item.get("disposition") or ("hostile" if item.get("category") == "enemy" else "neutral")).lower()
        try:
            disposition = NPCDisposition(disposition_raw)
        except ValueError:
            disposition = NPCDisposition.NEUTRAL
            notes.append("Отношение NPC не распознано; установлено neutral.")
        stat_block = None
        if isinstance(item.get("stat_block"), dict):
            # Structured import (Stage 5): normalize aliases/shorthands,
            # then validate with field-level errors. A valid block also
            # fills flat HP/AC fields that the document did not specify.
            result = validate_stat_block(item["stat_block"])
            if result["valid"]:
                stat_block = NPCStatBlock.model_validate(result["stat_block"])
                if maximum_raw is None and hp_raw is None and stat_block.hit_points:
                    maximum = hp = int(stat_block.hit_points)
                    notes = [n for n in notes if not n.startswith("HP не распознаны")]
                if item.get("ac") is None and stat_block.armor_class is not None:
                    ac = int(stat_block.armor_class)
                    notes = [n for n in notes if not n.startswith("КД не распознан")]
            else:
                details = "; ".join(
                    f"{e['field']}: {e['message']}" for e in result["errors"][:4]
                )
                notes.append(
                    "Боевой блок не прошёл проверку; отредактируй его в черновике "
                    "приключения перед импортом (" + details + ")."
                )
        location_name = str(item.get("location_name") or "").strip()
        if location_name not in location_names:
            location_name = None
        if item.get("level") is None:
            notes.append("Уровень не указан; временно установлен 1.")
        if notes:
            import_warnings.append(f"{npc_name}: " + "; ".join(notes[:6]))
        npc_objects.append(NPC(
            name=npc_name,
            race=race,
            char_class=char_class,
            level=max(1, min(20, _try_int(item.get("level")) or 1)),
            ability_scores=scores,
            hp=hp,
            max_hp=maximum,
            ac=ac,
            disposition=disposition,
            is_alive=bool(item.get("is_alive", True)),
            description=str(item.get("description") or "")[:5000],
            personality=str(item.get("personality") or "")[:3000],
            location_name=location_name,
            aliases=[str(x)[:100] for x in item.get("aliases", []) if isinstance(x, str)][:20],
            secrets=[str(x)[:500] for x in item.get("secrets", []) if isinstance(x, str)][:30],
            knowledge=([str(x)[:500] for x in item.get("knowledge", []) if isinstance(x, str)][:30] + notes[:20]),
            stat_block=stat_block,
        ))

    init_db()
    engine = get_engine()
    factory = get_session_factory(engine)
    with factory() as db:
        db.add(CampaignRow(
            id=campaign.id,
            name=campaign.name,
            created_at=campaign.created_at,
            player_names=[],
            current_location=campaign.current_location,
            interaction_count=0,
            combat_state_json=None,
        ))
        inserted_locations = set()
        for item in raw_locations:
            location_name = str(item.get("name") or "").strip()[:120]
            if not location_name or location_name in inserted_locations:
                continue
            inserted_locations.add(location_name)
            present = [npc.name for npc in npc_objects if npc.location_name == location_name]
            provided_npcs = item.get("npcs_present") if isinstance(item.get("npcs_present"), list) else []
            present = list(dict.fromkeys(present + [str(x) for x in provided_npcs if isinstance(x, str)]))
            db.add(LocationRow(
                campaign_id=campaign.id,
                name=location_name,
                description=str(item.get("description") or "")[:5000],
                arrival_hook=str(item.get("arrival_hook") or "")[:1000],
                connections=[str(x)[:120] for x in item.get("connections", []) if isinstance(x, str)][:30],
                exit_aliases={},
                npcs_present=present,
                items_available=[str(x)[:120] for x in item.get("items_available", []) if isinstance(x, str)][:100],
                item_descriptions={},
                state_flags={},
                unlocked_exits=[],
                generated=True,
                combat_zones=[],
                combat_triggers={},
                npc_roles={},
            ))
        for npc in npc_objects:
            db.add(NPCRow(
                campaign_id=campaign.id,
                name=npc.name,
                race=npc.race.value,
                char_class=npc.char_class.value if npc.char_class else None,
                level=npc.level,
                ability_scores=npc.ability_scores.model_dump(),
                hp=npc.hp,
                max_hp=npc.max_hp,
                ac=npc.ac,
                disposition=npc.disposition.value,
                is_alive=npc.is_alive,
                description=npc.description,
                personality=npc.personality,
                location_name=npc.location_name,
                aliases=npc.aliases,
                secrets=npc.secrets,
                knowledge=npc.knowledge,
                dialogue_history=[],
                stat_block_json=npc.stat_block.model_dump_json() if npc.stat_block else None,
            ))
        db.commit()

    try:
        from db.repositories.location_repo import LocationRepository

        with factory() as validation_db:
            import_warnings.extend(
                LocationRepository(validation_db).validate_campaign_graph(campaign.id)
            )
    except Exception as exc:
        import_warnings.append(f"Не удалось проверить граф локаций: {exc}")

    linked_peer = None
    if peer_id not in (None, ""):
        binding = bind_campaign_to_peer(campaign.id, peer_id)
        linked_peer = binding["peer_id"]
    return {
        "id": campaign.id,
        "name": campaign.name,
        "locations": len(location_names),
        "npcs": len(npc_objects),
        "peer_id": linked_peer,
        "warnings": import_warnings[:100],
    }


class AdminHandler(BaseHTTPRequestHandler):
    server_version = "DNDAdmin/1.0"

    def log_message(self, fmt: str, *args: object) -> None:
        logger.info("%s - %s", self.address_string(), fmt % args)

    def _send(self, status_code: int, body: bytes, content_type: str = "application/json; charset=utf-8") -> None:
        self.send_response(status_code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status_code: int, payload: object) -> None:
        self._send(status_code, _json_bytes(payload))

    def _read_json(self) -> dict[str, Any]:
        length = _int_value(self.headers.get("Content-Length", "0"), "Размер запроса", 0, 2_000_000)
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError("Некорректный JSON-запрос.") from exc
        if not isinstance(data, dict):
            raise ValueError("Ожидался JSON-объект.")
        return data

    def _check_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return False
        parsed = urlparse(origin)
        host = (parsed.hostname or "").lower()
        return (
            parsed.scheme in {"http", "https"}
            and host in {"127.0.0.1", "localhost", "::1"}
            and parsed.netloc == self.headers.get("Host", "")
        )

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        try:
            if path == "/":
                self._send(200, HTML_PAGE.encode("utf-8"), "text/html; charset=utf-8")
            elif re.fullmatch(r"/portraits/\d+", path):
                character_id = _int_value(path.rsplit("/", 1)[-1], "ID персонажа", 1, 2_147_483_647)
                portrait = read_character_portrait(character_id)
                if portrait is None:
                    self._json(404, {"error": "Портрет не найден."})
                else:
                    self._send(200, portrait, "image/webp")
            elif path.startswith("/illustrations/"):
                filename = unquote(path[len("/illustrations/"):])
                if not filename or "/" in filename or "\\" in filename or ".." in filename:
                    self._json(404, {"error": "Иллюстрация не найдена."})
                else:
                    file_path = ILLUSTRATIONS_DIR / filename
                    if not file_path.is_file():
                        self._json(404, {"error": "Иллюстрация не найдена."})
                    else:
                        content_type = "image/svg+xml" if file_path.suffix == ".svg" else "image/png"
                        self._send(200, file_path.read_bytes(), content_type)
            elif path == "/api/config":
                settings = load_provider_settings()
                provider = settings["provider"]
                self._json(200, {
                    **settings,
                    "has_api_key": has_provider_api_key(provider),
                    "providers": [
                        {"id": key, "label": value["label"], "base_url": value["base_url"]}
                        for key, value in PROVIDER_DEFAULTS.items()
                    ],
                    "key_env": None,
                })
            elif path == "/api/models":
                self._models()
            elif path == "/api/free-models":
                self._free_models()
            elif path == "/api/health":
                self._json(200, provider_health())
            elif path == "/api/bestiary":
                query = parse_qs(urlparse(self.path).query).get("q", [""])[0]
                self._json(200, {"bestiary": list_bestiary(query)})
            elif path == "/api/campaigns":
                self._json(200, {"campaigns": list_campaigns()})
            elif path == "/api/dice/roll":
                expr = parse_qs(urlparse(self.path).query).get("expr", ["1d20"])[0]
                self._json(200, roll_dice_expression(expr))
            elif path == "/api/player/cabinet":
                cid = _int_value(
                    parse_qs(urlparse(self.path).query).get("character_id", [""])[0],
                    "ID персонажа", 1, 2_147_483_647,
                )
                cabinet = player_cabinet(cid)
                self._json(200 if cabinet else 404, cabinet or {"error": "Персонаж не найден."})
            elif path.startswith("/api/campaigns/"):
                campaign_path = unquote(path[len("/api/campaigns/"):])
                if campaign_path.endswith("/combat"):
                    combat_id = campaign_path[: -len("/combat")].strip("/")
                    summary = campaign_combat_summary(combat_id)
                    self._json(200 if summary is not None else 404, summary or {"error": "Кампания не найдена."})
                    return
                if campaign_path.endswith("/bind"):
                    self._json(404, {"error": "Not found"})
                    return
                if campaign_path.endswith("/package"):
                    package_id = campaign_path[: -len("/package")].strip("/")
                    query = parse_qs(urlparse(self.path).query)
                    include_history = query.get("include_history", ["1"])[0] not in ("0", "false")
                    include_characters = query.get("include_characters", ["0"])[0] in ("1", "true")
                    package = export_campaign_package(
                        package_id,
                        include_history=include_history,
                        include_characters=include_characters,
                    )
                    self._json(200, package)
                    return
                detail = get_campaign_detail(campaign_path)
                self._json(200 if detail else 404, detail or {"error": "Кампания не найдена."})
            elif path == "/api/builder/catalog":
                from app.character_builder import builder_catalog, builder_catalog_5e

                if parse_qs(urlparse(self.path).query).get("ruleset", [""])[0] == "5e":
                    self._json(200, builder_catalog_5e())
                else:
                    self._json(200, builder_catalog())
            elif path == "/api/characters":
                self._json(200, {"characters": list_player_characters()})
            elif path == "/api/characters/archived":
                self._json(200, {"characters": list_archived_player_characters()})
            elif re.fullmatch(r"/api/characters/\d+/levelup", path):
                state = levelup_state(_int_value(path.split("/")[3], "ID персонажа", 1, 2_147_483_647))
                self._json(200 if state else 404, state or {"error": "Персонаж не найден."})
            elif re.fullmatch(r"/api/characters/\d+", path):
                detail = get_player_character_detail(_int_value(path.rsplit("/", 1)[-1], "ID персонажа", 1, 2_147_483_647))
                self._json(200 if detail else 404, {"character": detail} if detail else {"error": "Персонаж не найден."})
            elif path == "/api/adventures":
                self._json(200, {"adventures": list_adventures()})
            elif path.startswith("/api/adventures/"):
                adventure_id = path.split("/")[3]
                source = _read_adventure(adventure_id)
                draft_path = _adventure_dir(adventure_id) / "draft.json"
                draft = (
                    json.loads(draft_path.read_text(encoding="utf-8"))
                    if draft_path.exists() else None
                )
                self._json(200, {
                    "id": adventure_id,
                    "filename": source.get("filename"),
                    "characters_count": len(source.get("text", "")),
                    "preview_text": str(source.get("text", ""))[:5000],
                    "has_draft": draft_path.exists(),
                    "draft": draft,
                })
            else:
                self._json(404, {"error": "Not found"})
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
        except Exception:
            logger.exception("Admin GET failed: %s", path)
            self._json(500, {"error": "Внутренняя ошибка панели. Подробности записаны в лог."})

    def _models(self, override: dict[str, Any] | None = None) -> None:
        settings = load_provider_settings()
        override = override or {}
        provider = str(override.get("provider") or settings["provider"]).strip().lower()
        if provider not in PROVIDER_DEFAULTS:
            self._json(400, {"error": "Неизвестный провайдер ИИ."})
            return
        configured_base = settings["base_url"] if provider == settings["provider"] else PROVIDER_DEFAULTS[provider]["base_url"]
        base_url = str(override.get("base_url") or configured_base).strip().rstrip("/")
        api_key = str(override.get("api_key") or get_provider_api_key(provider)).strip()
        if provider == "vega" and not api_key:
            self._json(400, {"error": "Добавь VEGA_API_KEY в поле API-ключ или сохрани его в локальном .env."})
            return
        if provider != "ollama" and not base_url:
            self._json(400, {"error": "Укажи адрес OpenAI-совместимого API."})
            return
        try:
            models = _fetch_provider_models(provider, base_url, api_key)
            if provider == "opencode":
                models = _merge_models(models, _opencode_free_extras())
            free_count = sum(1 for model in models if model.get("free"))
            note = ""
            if provider == "vega":
                note = "Каталог API может не включать :free модели; доступность и цены проверяй в кабинете ВЕГА."
            elif provider == "opencode":
                note = "Каталог OpenCode доступен без ключа; для запросов нужен OPENCODE_API_KEY (OpenCode Go)."
            if free_count:
                note = (note + " · " if note else "") + f"Бесплатных моделей: {free_count}."
            self._json(200, {"models": models, "note": note, "free_count": free_count})
        except httpx.HTTPStatusError as exc:
            self._json(502, {"error": f"Сервис моделей вернул HTTP {exc.response.status_code}."})
        except (httpx.HTTPError, ValueError) as exc:
            self._json(502, {"error": f"Не удалось получить список моделей: {exc}"})

    def _free_models(self, override: dict[str, Any] | None = None) -> None:
        """Free chat models: OpenCode's curated list + the live catalog."""
        settings = load_provider_settings()
        override = override or {}
        provider = str(override.get("provider") or settings["provider"]).strip().lower()
        if provider not in PROVIDER_DEFAULTS:
            self._json(400, {"error": "Неизвестный провайдер ИИ."})
            return
        configured_base = settings["base_url"] if provider == settings["provider"] else PROVIDER_DEFAULTS[provider]["base_url"]
        base_url = str(override.get("base_url") or configured_base).strip().rstrip("/")
        api_key = str(override.get("api_key") or get_provider_api_key(provider)).strip()

        curated = [
            model for model in opencode_free_models()
            if str(model.get("provider") or "") == provider
        ]
        catalog: list[dict[str, Any]] = []
        catalog_error = ""
        if base_url:
            try:
                for model in _fetch_provider_models(provider, base_url, api_key):
                    if model.get("free") and model.get("chat"):
                        catalog.append({
                            **model,
                            "provider": provider,
                            "base_url": base_url,
                            "source": "catalog",
                        })
            except (httpx.HTTPError, ValueError) as exc:
                catalog_error = str(exc)
        if provider == "opencode":
            catalog = _merge_models(catalog, _opencode_free_extras())

        merged: dict[str, dict[str, Any]] = {}
        for model in curated:
            merged[model["id"]] = model
        for model in catalog:
            existing = merged.get(model["id"])
            if existing is not None:
                existing.setdefault("base_url", model["base_url"])
                existing.setdefault("context", model.get("context"))
            else:
                merged[model["id"]] = model
        models = sorted(
            merged.values(),
            key=lambda model: (str(model.get("label") or "").casefold(), model["id"]),
        )
        if curated and catalog:
            source = "opencode+catalog"
        elif curated:
            source = "opencode"
        else:
            source = "catalog"
        note = ""
        if not models and catalog_error:
            note = f"Каталог недоступен: {catalog_error}"
        elif not models:
            note = "Бесплатные модели не найдены — укажи ID модели вручную."
        if provider == "opencode" and not api_key:
            note = (
                note + " " if note else ""
            ) + "Для чата нужен OPENCODE_API_KEY (OpenCode Go); список доступен без ключа."
        self._json(200, {
            "models": models,
            "source": source,
            "free_count": len(models),
            "note": note,
        })

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if not self._check_origin():
            self._json(403, {"error": "Запрос отклонён: неверный Origin."})
            return
        try:
            if path == "/api/models":
                self._models(self._read_json())
            elif path == "/api/free-models":
                self._free_models(self._read_json())
            elif path == "/api/config":
                payload = self._read_json()
                result = save_provider_settings(
                    str(payload.get("provider") or ""),
                    str(payload.get("model") or ""),
                    str(payload.get("base_url") or ""),
                    str(payload.get("api_key") or ""),
                )
                self._json(200, {
                    **result,
                    "has_api_key": has_provider_api_key(result["provider"]),
                    "key_env": None,
                })
            elif path == "/api/test":
                settings = load_provider_settings()
                answer = AIClient().chat_text(
                    settings["model"],
                    [
                        {"role": "system", "content": "Отвечай кратко на русском языке."},
                        {"role": "user", "content": "Напиши: «Связь с моделью работает». Не добавляй ничего лишнего."},
                    ],
                    temperature=0.2,
                    max_tokens=80,
                    timeout=90.0,
                )
                self._json(200, {"model": settings["model"], "answer": answer[:1000]})
            elif path == "/api/adventures":
                self._upload_adventure()
            elif path == "/api/adventures/generate":
                payload = self._read_json()
                result = generate_adventure_draft(payload)
                if payload.get("import_now"):
                    result["import"] = import_adventure(result["id"], payload.get("peer_id"))
                self._json(201, result)
            elif path == "/api/illustrations/generate":
                payload = self._read_json()
                meta = generate_illustration(
                    str(payload.get("subject") or ""),
                    style=str(payload.get("style") or "fantasy")[:60],
                    mood=str(payload.get("mood") or "")[:200],
                    kind=str(payload.get("kind") or "scene")[:30],
                    seed=str(payload.get("seed") or ""),
                )
                self._json(200, {
                    "url": meta["url"], "filename": meta["filename"],
                    "prompt": meta["prompt"], "provider": meta["provider"],
                    "kind": meta["kind"], "subject": meta["subject"],
                })
            elif path == "/api/campaigns":
                result = create_campaign(self._read_json().get("name"))
                self._json(201, result)
            elif path.startswith("/api/campaigns/") and path.endswith("/rename"):
                campaign_id = unquote(path[len("/api/campaigns/"):-len("/rename")]).strip("/")
                rename_campaign(campaign_id, self._read_json().get("name"))
                self._json(200, {"ok": True})
            elif path.startswith("/api/campaigns/") and path.endswith("/archive"):
                campaign_id = unquote(path[len("/api/campaigns/"):-len("/archive")]).strip("/")
                self._json(200, archive_campaign(campaign_id))
            elif path.startswith("/api/campaigns/") and path.endswith("/characters/assign"):
                campaign_id = unquote(path[len("/api/campaigns/"):-len("/characters/assign")]).strip("/")
                result = assign_character_to_campaign(
                    campaign_id, self._read_json().get("character_id")
                )
                self._json(200, result)
            elif path.startswith("/api/campaigns/") and path.endswith("/characters/unassign"):
                campaign_id = unquote(path[len("/api/campaigns/"):-len("/characters/unassign")]).strip("/")
                unassign_character_from_campaign(
                    campaign_id, self._read_json().get("character_id")
                )
                self._json(200, {"ok": True})
            elif path.startswith("/api/campaigns/") and path.endswith("/locations"):
                campaign_id = unquote(path[len("/api/campaigns/"):-len("/locations")]).strip("/")
                create_location(campaign_id, self._read_json())
                self._json(201, {"ok": True})
            elif path.startswith("/api/campaigns/") and "/locations/" in path:
                prefix, location_name = path.split("/locations/", 1)
                campaign_id = unquote(prefix[len("/api/campaigns/"):]).strip("/")
                update_location(campaign_id, unquote(location_name), self._read_json())
                self._json(200, {"ok": True})
            elif path == "/api/campaigns/import-package":
                self._json(201, import_campaign_package_endpoint(self._read_json()))
            elif path.startswith("/api/campaigns/") and path.endswith("/factions"):
                campaign_id = unquote(path[len("/api/campaigns/"):-len("/factions")]).strip("/")
                self._json(200, campaign_factions_action(campaign_id, self._read_json()))
            elif path.startswith("/api/campaigns/") and path.endswith("/recap"):
                campaign_id = unquote(path[len("/api/campaigns/"):-len("/recap")]).strip("/")
                self._json(200, build_campaign_recap(campaign_id))
            elif path.startswith("/api/campaigns/") and path.endswith("/npcs"):
                campaign_id = unquote(path[len("/api/campaigns/"):-len("/npcs")]).strip("/")
                npc_id = create_npc(campaign_id, self._read_json())
                self._json(201, {"ok": True, "npc_id": npc_id})
            elif path.startswith("/api/campaigns/") and path.endswith("/bind"):
                campaign_id = unquote(path[len("/api/campaigns/"):-len("/bind")]).strip("/")
                payload = self._read_json()
                result = bind_campaign_to_peer(campaign_id, payload.get("peer_id"))
                self._json(200, result)
            elif path.startswith("/api/npcs/"):
                npc_id = _int_value(path.rsplit("/", 1)[-1], "ID NPC", 1, 2_147_483_647)
                update_npc(npc_id, self._read_json())
                self._json(200, {"ok": True})
            elif path == "/api/characters/create":
                from app.character_builder import create_character_row

                payload = self._read_json()
                vk_user_id = _int_value(
                    payload.get("vk_user_id"), "VK user_id", 1, 2_147_483_647
                )
                spec = payload.get("spec") if isinstance(payload.get("spec"), dict) else {}
                ruleset = str(payload.get("ruleset") or spec.get("ruleset") or "builder")
                character_id, _data = create_character_row(vk_user_id, spec, ruleset=ruleset)
                self._json(201, {
                    "ok": True, "id": character_id,
                    "character": get_player_character_detail(character_id),
                })
            elif re.fullmatch(r"/api/characters/\d+/custom-feature", path):
                character_id = _int_value(path.split("/")[3], "ID персонажа", 1, 2_147_483_647)
                self._json(200, add_custom_feature(character_id, self._read_json()))
            elif re.fullmatch(r"/api/characters/\d+/custom-feature/delete", path):
                character_id = _int_value(path.split("/")[3], "ID персонажа", 1, 2_147_483_647)
                self._json(200, delete_custom_feature(character_id, self._read_json()))
            elif re.fullmatch(r"/api/characters/\d+/levelup/next", path):
                character_id = _int_value(path.split("/")[3], "ID персонажа", 1, 2_147_483_647)
                self._json(200, level_up_next(character_id))
            elif re.fullmatch(r"/api/characters/\d+/levelup/apply", path):
                character_id = _int_value(path.split("/")[3], "ID персонажа", 1, 2_147_483_647)
                self._json(200, apply_levelup_choice_web(character_id, self._read_json()))
            elif re.fullmatch(r"/api/characters/\d+/portrait", path):
                character_id = _int_value(path.split("/")[3], "ID персонажа", 1, 2_147_483_647)
                raw = self._read_portrait_upload()
                self._json(200, save_character_portrait(character_id, raw))
            elif re.fullmatch(r"/api/characters/\d+/illustration", path):
                character_id = _int_value(path.split("/")[3], "ID персонажа", 1, 2_147_483_647)
                self._json(200, generate_character_illustration(character_id, self._read_json()))
            elif re.fullmatch(r"/api/characters/\d+/portrait/remove", path):
                character_id = _int_value(path.split("/")[3], "ID персонажа", 1, 2_147_483_647)
                remove_character_portrait(character_id)
                self._json(200, {"ok": True})
            elif re.fullmatch(r"/api/characters/\d+/archive", path):
                character_id = _int_value(path.split("/")[3], "ID персонажа", 1, 2_147_483_647)
                payload = self._read_json()
                result = archive_player_character(character_id, payload.get("confirm_name"))
                self._json(200, {"ok": True, **result})
            elif re.fullmatch(r"/api/characters/\d+/restore", path):
                character_id = _int_value(path.split("/")[3], "ID персонажа", 1, 2_147_483_647)
                result = restore_player_character(character_id)
                self._json(200, {"ok": True, **result})
            elif re.fullmatch(r"/api/characters/\d+/import-dice20", path):
                character_id = _int_value(path.split("/")[3], "ID персонажа", 1, 2_147_483_647)
                result = import_dice20_character(character_id, self._read_dice20_json_upload())
                self._json(200, result)
            elif re.fullmatch(r"/api/characters/\d+/hit-dice", path):
                character_id = _int_value(path.split("/")[3], "ID персонажа", 1, 2_147_483_647)
                result = update_player_character_hit_dice(character_id, self._read_json())
                self._json(200, result)
            elif path.startswith("/api/characters/"):
                character_id = _int_value(path.rsplit("/", 1)[-1], "ID персонажа", 1, 2_147_483_647)
                update_player_character(character_id, self._read_json())
                self._json(200, {"ok": True})
            elif path.startswith("/api/adventures/") and path.endswith("/statblock"):
                adventure_id = path.split("/")[3]
                payload = self._read_json()
                edits = payload.get("edits") if isinstance(payload.get("edits"), dict) else {}
                if "stat_block" in payload:
                    result = edit_adventure_stat_block(
                        adventure_id, payload.get("npc_name"), None,
                        replacement=payload.get("stat_block"),
                    )
                else:
                    result = edit_adventure_stat_block(
                        adventure_id, payload.get("npc_name"), edits,
                    )
                self._json(200, result)
            elif path.startswith("/api/adventures/") and path.endswith("/parse"):
                adventure_id = path.split("/")[3]
                draft = parse_adventure(adventure_id)
                self._json(200, {"draft": draft})
            elif path.startswith("/api/adventures/") and path.endswith("/import"):
                adventure_id = path.split("/")[3]
                payload = self._read_json()
                result = import_adventure(adventure_id, payload.get("peer_id"))
                self._json(200, result)
            else:
                self._json(404, {"error": "Not found"})
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
        except Exception:
            logger.exception("Admin POST failed: %s", path)
            self._json(500, {"error": "Внутренняя ошибка панели. Подробности записаны в лог."})


    def _read_portrait_upload(self) -> bytes:
        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type.lower():
            raise ValueError("Ожидался файл изображения в multipart/form-data.")
        length = _int_value(
            self.headers.get("Content-Length", "0"),
            "Размер изображения", 1, MAX_PORTRAIT_UPLOAD_BYTES + 64_000,
        )
        body = self.rfile.read(length)
        envelope = (
            f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8")
            + body
        )
        message = BytesParser(policy=default).parsebytes(envelope)
        file_part = next(
            (part for part in message.iter_parts()
             if part.get_content_disposition() == "form-data"
             and part.get_param("name", header="content-disposition") == "file"),
            None,
        )
        if file_part is None:
            raise ValueError("В запросе не найден файл изображения.")
        raw = file_part.get_payload(decode=True) or b""
        if not raw:
            raise ValueError("Файл изображения пуст.")
        if len(raw) > MAX_PORTRAIT_UPLOAD_BYTES:
            raise ValueError("Изображение слишком большое (максимум 8 МБ).")
        return raw

    def _read_dice20_json_upload(self) -> dict[str, Any]:
        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type.lower():
            raise ValueError("Ожидался JSON-файл Dice20 в multipart/form-data.")
        length = _int_value(
            self.headers.get("Content-Length", "0"),
            "Размер JSON-файла", 1, MAX_CHARACTER_JSON_BYTES + 64_000,
        )
        body = self.rfile.read(length)
        envelope = (
            f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8")
            + body
        )
        message = BytesParser(policy=default).parsebytes(envelope)
        file_part = next(
            (
                part for part in message.iter_parts()
                if part.get_content_disposition() == "form-data"
                and part.get_param("name", header="content-disposition") == "file"
            ),
            None,
        )
        if file_part is None:
            raise ValueError("В запросе не найден JSON-файл.")
        filename = Path(str(file_part.get_filename() or "character.json")).name
        if not filename.casefold().endswith(".json"):
            raise ValueError("Для импорта нужен файл с расширением .json.")
        raw = file_part.get_payload(decode=True) or b""
        if not raw:
            raise ValueError("JSON-файл пуст.")
        if len(raw) > MAX_CHARACTER_JSON_BYTES:
            raise ValueError("JSON-файл слишком большой (максимум 2 МБ).")
        try:
            payload = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError("Файл не является корректным UTF-8 JSON.") from exc
        if not isinstance(payload, dict):
            raise ValueError("Корень JSON должен быть объектом.")
        return payload

    def _upload_adventure(self) -> None:
        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type.lower():
            raise ValueError("Ожидался multipart/form-data с файлом.")
        length = _int_value(self.headers.get("Content-Length", "0"), "Размер файла", 1, MAX_UPLOAD_BYTES)
        body = self.rfile.read(length)
        envelope = (
            f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8")
            + body
        )
        message = BytesParser(policy=default).parsebytes(envelope)
        file_part = next(
            (
                part for part in message.iter_parts()
                if part.get_content_disposition() == "form-data"
                and part.get_param("name", header="content-disposition") == "file"
            ),
            None,
        )
        if file_part is None:
            raise ValueError("В запросе не найден файл.")
        filename = Path(str(file_part.get_filename() or "adventure")).name
        raw = file_part.get_payload(decode=True) or b""
        if not raw:
            raise ValueError("Файл пуст.")
        text = extract_adventure_text(filename, raw)
        adventure_id = uuid.uuid4().hex
        folder = _adventure_dir(adventure_id)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "source.json").write_text(
            json.dumps({"filename": filename, "text": text}, ensure_ascii=False),
            encoding="utf-8",
        )
        self._json(200, {
            "id": adventure_id,
            "filename": filename,
            "characters_count": len(text),
        })


def main() -> None:
    parser = argparse.ArgumentParser(description="Локальная панель управления D&D VK Bot")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    server = ThreadingHTTPServer(("127.0.0.1", args.port), AdminHandler)
    print(f"D&D Admin Panel: http://127.0.0.1:{args.port}")
    print("Сервер доступен только на этом компьютере. Остановить: Ctrl+C")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nЗавершение панели управления…")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
