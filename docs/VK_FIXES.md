# VK bot fixes — current branch

This branch addresses the issues observed in the VK group transcript.

## Fixed

- A message explicitly starting a new adventure (including "Начинаем новое приключение...") now creates a separate RealmAI campaign instead of continuing the previous campaign.
- The opening prompt is passed directly into the scene generator. Opening narration is restricted to the environment; the narrator must not invent player-character movement, gestures, dialogue, thoughts, decisions or reactions.
- Previous campaign rows, messages and journal facts are retained. The new session uses a fresh message-history boundary and a fresh world-fact boundary.
- PDF imports are validated before a pending character draft is created. Unknown names, class, level, HP, AC or ability values are rejected instead of being presented as a seemingly valid "Unknown character".
- The D&D 2024 sheet parser reads current HP, maximum HP and AC from separate fields. For the known sheet layout: `text_6agjh` = current HP, `text_9efgi` = maximum HP, `text_16wgea` = AC.
- Pending imports remain keyed by VK user ID, so one group member cannot confirm or cancel another member's import.
- Character cards and party context use live current/max HP and recover AC from the correct source field for legacy cards.
- Skill inference now handles all 18 skills using the existing deterministic matcher instead of only a small subset of perception/search phrasing.
- Ability checks apply the D&D 2024 rule: a natural 1 or 20 is not an automatic failure or success on an ability check. The physical d20 result is combined with the character's recorded bonus.
- Common natural-language combat intents are detected before the free-form fallback.

## Important: VK combat is not yet integrated

The RealmAI combat engine and Discord combat lifecycle exist, but the VK adapter does not yet convert confirmed VK character sheets into engine `Character` objects, populate `GameSession.characters`, or run a VK turn manager. The Discord `CombatTurnManager` cannot be reused directly in VK.

For that reason, a detected combat action currently receives an explicit "not resolved" response. No initiative, hit, miss, damage, enemy turn or resource consumption is claimed or applied by that guard. This is intentional and prevents the LLM from fabricating mechanics.

Required next stage for full VK combat:
1. Add a validated sheet-to-engine character adapter (race, class, scores, proficiency, AC, HP, skills, equipment).
2. Add/validate persistent enemy stat blocks for VK locations.
3. Add a VK combat session adapter: party-wide initiative, turn order, action budgets, target resolution, status and end-of-combat persistence.
4. Decide and implement the physical-roll protocol for player attack rolls, damage rolls, saving throws and enemy rolls.
5. Add integration tests for a multi-player encounter before enabling the combat entry point.

## Verification

GitHub Actions workflow `.github/workflows/vk-regression.yml` compiles the project and runs the VK regression tests under Python 3.12. The current branch's latest recorded run passed: 19 tests passed, and compileall passed.

The CI run does not exercise a live VK connection, Ollama inference, the real campaign database, or an end-to-end combat encounter.
