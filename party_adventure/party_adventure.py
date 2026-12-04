#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Мини-приключение D&D: отряд бард/следопыт/варвар/воин. Только Python stdlib."""
import json, random, os
from pathlib import Path
SAVE = Path(__file__).with_name('party_save.json')

DEFAULT = {
 'title':'Тени над Серым Бродом','scene':0,'round':1,'gold':18,'potions':2,
 'party':[
  {'name':'Лиора','role':'Бард','hp':27,'max':27,'ac':14,'atk':4,'dmg':'1d8+2','stat':'CHA','bonus':6,'skill':'Убеждение','special':'Вдохновение','uses':3},
  {'name':'Тарен','role':'Следопыт','hp':34,'max':34,'ac':15,'atk':5,'dmg':'1d8+3','stat':'DEX','bonus':6,'skill':'Выживание','special':'Меткий выстрел','uses':2},
  {'name':'Брум','role':'Варвар','hp':42,'max':42,'ac':14,'atk':6,'dmg':'1d12+4','stat':'STR','bonus':5,'skill':'Атлетика','special':'Ярость','uses':2},
  {'name':'Эдрик','role':'Воин','hp':38,'max':38,'ac':18,'atk':6,'dmg':'1d8+4','stat':'STR','bonus':5,'skill':'Атлетика','special':'Второе дыхание','uses':1},
 ], 'enemies':[],'flags':[]}

def load():
 if SAVE.exists():
  try: return json.loads(SAVE.read_text(encoding='utf-8'))
  except Exception: pass
 return json.loads(json.dumps(DEFAULT))
def save(g): SAVE.write_text(json.dumps(g,ensure_ascii=False,indent=2),encoding='utf-8')
def d(sides): return random.randint(1,sides)
def roll(expr):
 a=expr.split('d'); n=int(a[0]); tail=a[1];
 if '+' in tail: sides,mod=tail.split('+'); mod=int(mod)
 elif '-' in tail: sides,mod=tail.split('-'); mod=-int(mod)
 else: sides,mod=tail,0
 vals=[d(int(sides)) for _ in range(n)]; return sum(vals)+mod, vals, mod
def line(): print('─'*58)
def status(g):
 line(); print(f"{g['title']} | Раунд {g['round']} | Золото: {g['gold']} | Зелья: {g['potions']}")
 for p in g['party']: print(f"{p['name']} — {p['role']}: {p['hp']}/{p['max']} HP | КД {p['ac']} | {p['special']}: {p['uses']}")
 if g['enemies']:
  print('Противники: '+'; '.join(f"{e['name']} {e['hp']}/{e['max']} HP (КД {e['ac']})" for e in g['enemies'] if e['hp']>0))
 line()
def check(g, who, dc, label):
 p=g['party'][who]; r=d(20); total=r+p['bonus']; print(f"{p['name']}: d20({r}) + {p['bonus']} = {total} против КС {dc} — {'УСПЕХ' if total>=dc else 'ПРОВАЛ'} ({label})")
 return total>=dc
def encounter(g):
 g['enemies']=[{'name':'Разбойник у переправы','hp':18,'max':18,'ac':13,'atk':4,'dmg':'1d6+2'}, {'name':'Голодный волк','hp':14,'max':14,'ac':12,'atk':4,'dmg':'1d8+2'}]
 print('\nИз тумана выходят разбойник и огромный волк. Бой начинается!')
def attack(g, idx, target):
 p=g['party'][idx]; alive=[e for e in g['enemies'] if e['hp']>0]
 if not alive: print('Противников больше нет.'); return
 if target<0 or target>=len(g['enemies']) or g['enemies'][target]['hp']<=0: target=next(i for i,e in enumerate(g['enemies']) if e['hp']>0)
 e=g['enemies'][target]; r=d(20); total=r+p['atk']; print(f"{p['name']} атакует {e['name']}: d20({r}) + {p['atk']} = {total} против КД {e['ac']}.")
 if r==1 or total<e['ac']: print('Промах.'); return
 dmg,vals,mod=roll(p['dmg']);
 if r==20: dmg*=2; print('Критическое попадание!')
 e['hp']=max(0,e['hp']-dmg); print(f"Попадание: {p['dmg']} [{vals}] + модификатор {mod} = {dmg} урона. Осталось {e['hp']} HP.")
def enemy_turn(g):
 for e in g['enemies']:
  if e['hp']<=0: continue
  targets=[p for p in g['party'] if p['hp']>0]
  if not targets: break
  p=min(targets,key=lambda x:x['hp']/x['max']); r=d(20); total=r+e['atk'];
  print(f"{e['name']} атакует {p['name']}: {r}+{e['atk']}={total} против КД {p['ac']}.")
  if r!=1 and (r==20 or total>=p['ac']):
   dmg,_,_=roll(e['dmg']); dmg*=2 if r==20 else 1; p['hp']=max(0,p['hp']-dmg); print(f"Получено {dmg} урона. HP {p['hp']}/{p['max']}.")
  else: print('Промах!')
def combat(g):
 while any(e['hp']>0 for e in g['enemies']) and any(p['hp']>0 for p in g['party']):
  status(g)
  for i,p in enumerate(g['party']):
   if p['hp']<=0 or not any(e['hp']>0 for e in g['enemies']): continue
   print(f"\nХод: {p['name']} ({p['role']}).")
   if p['role']=='Бард': print('1 Атака | 2 Вдохновение: союзник получает +1d6 к следующей проверке/атаке')
   elif p['role']=='Следопыт': print('1 Атака | 2 Меткий выстрел: усиленная атака (+1d8), расходует заряд')
   elif p['role']=='Варвар': print('1 Атака | 2 Ярость: +2 к урону до конца боя, расходует заряд')
   else: print('1 Атака | 2 Второе дыхание: восстановить 1d10+3 HP')
   cmd=input('Действие [1/2, Enter=атака]: ').strip() or '1'
   if cmd=='2' and p['role']=='Бард' and p['uses']>0:
    p['uses']-=1; ally=min((x for x in g['party'] if x['hp']>0 and x is not p),key=lambda x:x['hp']/x['max'],default=p); ally['bonus']+=3; print(f"Лиора вдохновляет {ally['name']}: +3 к следующей проверке (упрощённый тестовый эффект).")
   elif cmd=='2' and p['role']=='Следопыт' and p['uses']>0:
    p['uses']-=1; attack(g,i,0); e=next((x for x in g['enemies'] if x['hp']>0),None)
    if e: dmg,_,_=roll('1d8'); e['hp']=max(0,e['hp']-dmg); print(f"Дополнительный урон меткого выстрела: {dmg}.")
   elif cmd=='2' and p['role']=='Варвар' and p['uses']>0:
    p['uses']-=1; p['dmg']='1d12+6'; print('Брум входит в ярость: +2 к урону.'); attack(g,i,0)
   elif cmd=='2' and p['role']=='Воин' and p['uses']>0:
    p['uses']-=1; heal=min(p['max']-p['hp'],d(10)+3); p['hp']+=heal; print(f"Эдрик восстанавливает {heal} HP.")
   else: attack(g,i,0)
  if any(e['hp']>0 for e in g['enemies']) and any(p['hp']>0 for p in g['party']): enemy_turn(g); g['round']+=1; save(g)
 if all(p['hp']<=0 for p in g['party']): print('\nОтряд пал. Приключение окончено.'); g['flags'].append('defeat')
 else: print('\nПобеда! Разбойник и волк повержены.'); g['gold']+=12; g['flags'].append('bridge_cleared')
 g['enemies']=[]; save(g)
def intro(g):
 print('\nТЕНИ НАД СЕРЫМ БРОДОМ')
 print('Четверо искателей приключений прибыли в деревню, где каждую ночь')
 print('исчезают путники. Староста просит проверить старый мост и мельницу.')
 print('\nЛиора, бард, замечает испуганного мальчика у колодца.')
 print('Тарен видит свежие следы, уходящие к переправе. Брум уже сжимает топор,')
 print('а Эдрик проверяет ремни щита.')
def main():
 g=load(); intro(g)
 while True:
  print('\nКоманды: 1 разговор | 2 осмотреть следы | 3 идти к мосту | 4 листы персонажей | 5 статус | 6 зелье | save | reset | quit')
  c=input('> ').strip().lower()
  if c in ('quit','выход','q'): save(g); print('Сохранено.'); break
  elif c=='save': save(g); print('Игра сохранена.')
  elif c=='reset':
   if SAVE.exists(): SAVE.unlink()
   g=json.loads(json.dumps(DEFAULT)); print('Новая игра.')
  elif c=='1':
   print('Мальчик шепчет: «Они приходят со стороны старой мельницы. Я слышал звон цепей».')
   print('Лиора может успокоить его, а Тарен — уточнить детали.')
   check(g,0,13,'Убеждение')
  elif c=='2':
   print('Следы уводят к мосту. На грязи видны отпечатки сапог и волчьих лап.')
   check(g,1,12,'Выживание')
  elif c=='3':
   if 'bridge_cleared' in g['flags']: print('Мост уже очищен. Следующая цель — старая мельница.')
   else: encounter(g); combat(g)
  elif c=='4':
   for p in g['party']: print(f"{p['name']} — {p['role']}: HP {p['hp']}/{p['max']}, КД {p['ac']}, атака +{p['atk']}, урон {p['dmg']}")
  elif c=='5': status(g)
  elif c=='6':
   if g['potions']<=0: print('Зелий не осталось.')
   else:
    alive=[p for p in g['party'] if 0<p['hp']<p['max']]
    if not alive: print('Никому не нужно лечение.')
    else:
     for i,p in enumerate(g['party']): print(f"{i}: {p['name']} {p['hp']}/{p['max']}")
     try: i=int(input('Кому дать зелье? ')); p=g['party'][i]; heal,_v,_m=roll('2d4+2'); old=p['hp']; p['hp']=min(p['max'],p['hp']+heal); g['potions']-=1; print(f"{p['name']} восстановил {p['hp']-old} HP."); save(g)
     except (ValueError,IndexError): print('Неверный номер.')
  else: print('Не понял команду.')
if __name__=='__main__': main()
