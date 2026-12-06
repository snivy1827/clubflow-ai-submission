# Submission source-review copy; upstream production files were not edited.
import asyncio, json, logging, os, time, re
from datetime import datetime,timedelta,timezone
import aiosqlite, discord
from discord.ext import commands,tasks
from cogs.dm_audit import send_audited_dm
from review_policy import can_review, policy_for, review_description
DB_PATH=os.getenv('DB_PATH','data/bot.db'); TW=timezone(timedelta(hours=8))
WORKFLOW_VERSION='2026-10-01-v38-public-overdue-record'


def can_edit_workflow_step(status: str) -> bool:
    """流程 Step 在提交驗收前可編輯；退回後重新開放；待驗收與完成後鎖定。"""
    return status not in ('pending_review', 'completed', 'cancelled')


def should_notify_workflow_step_edit(task: dict, step: dict) -> bool:
    """只通知目前進行中的 Step；尚未輪到的 Step 不通知。"""
    return (
        can_edit_workflow_step(step.get('status') or '')
        and int(task.get('current_step_id') or 0) == int(step.get('step_id') or 0)
    )

ARCHIVE_HOURS=max(1,int(os.getenv('TASK_ARCHIVE_DELAY_HOURS','24')))
def now():return int(time.time())
def fmt(x):return '未設定' if not x else datetime.fromtimestamp(int(x),TW).strftime('%Y-%m-%d %H:%M')
def format_overdue_notice(*,task_title,step_order,step_title,assignee_id,deadline_text):
 return (f"⚠️ **流程步驟已逾期**\n任務：**{task_title}**\nStep {step_order}：**{step_title}**\n"
         f"負責人：<@{assignee_id}>\n原期限：`{deadline_text}`\n目前仍未完成，請儘速處理。")
def format_reminder_notice(*,task_title,step_title,deadline_text):
 body=(f"🔔 流程任務提醒｜**{task_title}**\n"
       f"目前步驟：**{step_title}**\n"
       f"階段期限：{deadline_text}\n"
       "請確認目前狀態。")
 return body+"\n\n私訊我輸入 `!tasks` 可查看全部未完成工作。"
def reminder_reference_ts(step: dict) -> int:
 accepted=int(step.get('accepted_ts') or 0)
 if accepted>0:return accepted
 return int(step.get('reminder_anchor_ts') or step.get('created_ts') or 0)
def recurring_reminder_due(step: dict, timestamp: int):
 interval=int(step.get('reminder_interval_seconds') or 0)
 anchor=reminder_reference_ts(step)
 if step.get('reminder_mode')=='recurring' and interval>0 and timestamp-anchor>=interval:
  return True,f"r:{timestamp//interval}"
 return False,''
def dt(v):
 for f in ('%Y-%m-%d %H:%M','%Y/%m/%d %H:%M'):
  try:return int(datetime.strptime(v.strip(),f).replace(tzinfo=TW).timestamp())
  except:pass
 raise ValueError('時間格式請用 2026-10-15 23:59')
def rem(v,multi=True):
 out=[]
 for p in re.split(r'[,，、;\n]+',(v or '').strip().lower()):
  if not p:continue
  m=re.fullmatch(r'(\d+)\s*(d|天|h|小時|小时|m|分|分鐘|分钟)',p.strip())
  if not m:raise ValueError('提醒格式例如：3天, 12小時')
  n=int(m.group(1));u=m.group(2);out.append(n*(86400 if u in {'d','天'} else 3600 if u in {'h','小時','小时'} else 60))
 if not multi and len(out)!=1:raise ValueError('定期提醒只能一個週期')
 return sorted(set(out),reverse=True)
def parse_reminder_values(raw,multiple=False):
 raw=(raw or '').strip()
 if not raw:raise ValueError('請輸入提醒時間，例如 14d、3天、12小時。')
 parts=[x.strip() for x in re.split(r'[,，、]+',raw) if x.strip()] if multiple else [raw]
 vals=[]
 for part in parts:
  m=re.fullmatch(r'(\d+(?:\.\d+)?)\s*(d|day|days|天|h|hr|hrs|hour|hours|小時|m|min|mins|minute|minutes|分鐘)',part,re.I)
  if not m:raise ValueError(f'無法辨識「{part}」。可使用 14d、3天、12小時、30分鐘。')
  n=float(m.group(1));u=m.group(2).lower()
  if u in ('d','day','days','天'):sec=int(n*86400)
  elif u in ('h','hr','hrs','hour','hours','小時'):sec=int(n*3600)
  else:sec=int(n*60)
  if sec<=0:raise ValueError('提醒時間必須大於 0。')
  vals.append(sec)
 return vals

class Create(discord.ui.Modal,title='建立流程任務'):
 def __init__(self,c,cat):
  super().__init__();self.c=c;self.cat=cat;self.n=discord.ui.TextInput(label='流程任務名稱');self.d=discord.ui.TextInput(label='最終截止時間',placeholder='2026-12-20 23:59');self.x=discord.ui.TextInput(label='流程說明',style=discord.TextStyle.paragraph)
  [self.add_item(z) for z in (self.n,self.d,self.x)]
 async def on_submit(self,i):
  try:d=dt(str(self.d.value))
  except ValueError as e:return await i.response.send_message(str(e),ephemeral=True)
  await i.response.defer(ephemeral=True);th=await self.c.create(i.guild.id,i.user.id,str(self.n.value),self.cat,d,str(self.x.value));await i.followup.send(f'✅ 已建立：{th.mention}，請進貼文新增步驟。',ephemeral=True)
class Cat(discord.ui.Select):
 def __init__(self,c,o):super().__init__(placeholder='選外層標籤',options=o[:25]);self.c=c
 async def callback(self,i):await i.response.send_modal(Create(self.c,self.values[0]))
class CatV(discord.ui.View):
 def __init__(self,c,o):super().__init__(timeout=180);self.add_item(Cat(c,o))
class Step(discord.ui.Modal,title='新增流程步驟'):
 def __init__(self,c,t,g,u,mode,activation='linear',deps=None,insert_before=None,unaccepted_seconds=0):
  super().__init__();self.c=c;self.t=t;self.g=g;self.u=int(u);self.mode=mode;self.activation=activation;self.deps=list(deps or []);self.insert_before=insert_before;self.unaccepted_seconds=int(unaccepted_seconds or 0);self.n=discord.ui.TextInput(label='步驟名稱');self.d=discord.ui.TextInput(label='步驟期限（可留空）',placeholder='格式 YYYY-MM-DD HH:MM，例如 2026-09-24 23:59；可留空',required=False);self.x=discord.ui.TextInput(label='步驟說明（可留空）',style=discord.TextStyle.paragraph,required=False);[self.add_item(z) for z in (self.n,self.d,self.x)];self.r=None
  if mode=='deadline':self.r=discord.ui.TextInput(label='截止前多久提醒',placeholder='3天,12小時；留空=1天前',required=False);self.add_item(self.r)
  if mode=='recurring':self.r=discord.ui.TextInput(label='每隔多久提醒',placeholder='3天 或 12小時');self.add_item(self.r)
 async def on_submit(self,i):
  try:
   d=dt(str(self.d.value)) if str(self.d.value or '').strip() else 0;rv=str(self.r.value or '') if self.r else ''
   if self.mode=='deadline':
    if not d:raise ValueError('使用截止前提醒時，必須設定本步驟期限。')
    b=rem(rv) if rv.strip() else [86400];inter=0
   elif self.mode=='recurring':b=[];inter=rem(rv,False)[0]
   else:b=[];inter=0
   if self.mode=='recurring' and inter<3600:raise ValueError('最低1小時')
  except ValueError as e:return await i.response.send_message(str(e),ephemeral=True)
  await i.response.defer(ephemeral=True);s=await self.c.add(self.t,str(self.n.value),str(self.x.value or ''),self.g,self.u,d,self.mode,b,inter,self.activation,self.deps,self.insert_before,self.unaccepted_seconds);await i.followup.send(f"✅ 新增 Step {s['step_order']}：{s['title']}",ephemeral=True)
class StepUnacceptedModal(discord.ui.Modal,title='未確認收到自動提醒'):
 def __init__(self,c,t,g,u,activation,deps,insert_before=None):
  super().__init__();self.c=c;self.t=t;self.g=g;self.u=u;self.activation=activation;self.deps=deps;self.insert_before=insert_before
  self.v=discord.ui.TextInput(label='啟動後多久未確認提醒一次',placeholder='例如 2d、3天、12h',max_length=32);self.add_item(self.v)
 async def on_submit(self,i):
  try:sec=rem(str(self.v.value),False)[0]
  except ValueError as e:return await i.response.send_message(str(e),ephemeral=True)
  if sec<3600:return await i.response.send_message('未確認提醒最低 1 小時。',ephemeral=True)
  await i.response.send_message('🔔 接著設定本 Step 的工作提醒：',view=CreateRV(self.c,self.t,self.g,self.u,self.activation,self.deps,self.insert_before,sec),ephemeral=True)
class StepUnacceptedView(discord.ui.View):
 def __init__(self,c,t,g,u,activation,deps,insert_before=None):super().__init__(timeout=180);self.c=c;self.t=t;self.g=g;self.u=u;self.activation=activation;self.deps=deps;self.insert_before=insert_before
 @discord.ui.button(label='設定未確認提醒',emoji='📬',style=discord.ButtonStyle.primary)
 async def set_(self,i,b):await i.response.send_modal(StepUnacceptedModal(self.c,self.t,self.g,self.u,self.activation,self.deps,self.insert_before))
 @discord.ui.button(label='不設定',emoji='➡️',style=discord.ButtonStyle.secondary)
 async def skip(self,i,b):await i.response.send_message('🔔 接著設定本 Step 的工作提醒：',view=CreateRV(self.c,self.t,self.g,self.u,self.activation,self.deps,self.insert_before,0),ephemeral=True)

class CreateRV(discord.ui.View):
 def __init__(self,c,t,g,u,activation,deps,insert_before=None,unaccepted_seconds=0):super().__init__(timeout=180);self.c=c;self.t=t;self.g=g;self.u=u;self.activation=activation;self.deps=deps;self.insert_before=insert_before;self.unaccepted_seconds=int(unaccepted_seconds or 0)
 @discord.ui.button(label='截止前提醒',emoji='⏰',style=discord.ButtonStyle.primary)
 async def a(self,i,b):await i.response.send_modal(Step(self.c,self.t,self.g,self.u,'deadline',self.activation,self.deps,self.insert_before,self.unaccepted_seconds))
 @discord.ui.button(label='定期提醒',emoji='🔁')
 async def b(self,i,b):await i.response.send_modal(Step(self.c,self.t,self.g,self.u,'recurring',self.activation,self.deps,self.insert_before,self.unaccepted_seconds))
 @discord.ui.button(label='不提醒',emoji='🔕')
 async def c_(self,i,b):await i.response.send_modal(Step(self.c,self.t,self.g,self.u,'none',self.activation,self.deps,self.insert_before,self.unaccepted_seconds))
class CreateDepSelect(discord.ui.Select):
 def __init__(self,c,t,g,u,steps,insert_before=None):
  opts=[discord.SelectOption(label=f"Step {x['step_order']}｜{x['title']}"[:100],value=str(x['step_id'])) for x in steps[:25]]
  super().__init__(placeholder='選擇前置 Step（可複選）',min_values=1,max_values=min(25,len(opts)),options=opts);self.c=c;self.t=t;self.g=g;self.u=u;self.insert_before=insert_before
 async def callback(self,i):
  ids=[int(x) for x in self.values];ss=await self.c.steps(self.t['task_id']);picked=[x for x in ss if int(x['step_id']) in ids]
  chosen='\n'.join(f"☑ Step {x['step_order']}｜{x['title']}" for x in picked)
  others=[x for x in ss if int(x['step_id']) not in ids]
  excluded=('\n未選取的其他 Step **不影響此 Step 啟動**：'+ '、'.join(f"Step {x['step_order']}" for x in others)) if others else ''
  await i.response.send_message(
   f"🔗 **前置條件確認**\n以下 Step 必須 **全部完成** 才會啟動新 Step：\n{chosen}{excluded}\n\n接著設定未確認收到提醒：",
   view=StepUnacceptedView(self.c,self.t,self.g,self.u,'dependencies',ids,self.insert_before),ephemeral=True
  )
class CreateDepView(discord.ui.View):
 def __init__(self,c,t,g,u,steps,insert_before=None):super().__init__(timeout=180);self.add_item(CreateDepSelect(c,t,g,u,steps,insert_before))
class CreatePositionSelect(discord.ui.Select):
 def __init__(self,c,t,g,u,steps):
  opts=[discord.SelectOption(label='放在最後',value='last')]
  opts += [discord.SelectOption(label=f"插入 Step {x['step_order']} 前"[:100],value=str(x['step_id']),description=x['title'][:100]) for x in steps[:24]]
  super().__init__(placeholder='📍 選擇顯示位置',min_values=1,max_values=1,options=opts);self.c=c;self.t=t;self.g=g;self.u=u
 async def callback(self,i):
  target=None if self.values[0]=='last' else int(self.values[0])
  await i.response.send_message('🔗 接著設定前置工作：',view=CreateDesignerView(self.c,self.t,self.g,self.u,target),ephemeral=True)
class CreatePositionView(discord.ui.View):
 def __init__(self,c,t,g,u,steps):super().__init__(timeout=180);self.add_item(CreatePositionSelect(c,t,g,u,steps))

class CreateDesignerView(discord.ui.View):
 def __init__(self,c,t,g,u,insert_before=None):super().__init__(timeout=180);self.c=c;self.t=t;self.g=g;self.u=u;self.insert_before=insert_before
 @discord.ui.select(
  placeholder='選擇這個 Step 在流程中的位置',
  min_values=1,max_values=1,
  options=[
   discord.SelectOption(label='立即啟動',description='建立後直接開始，可與其他工作平行',value='immediate',emoji='▶️'),
   discord.SelectOption(label='接在上一個 Step 後',description='一般線性流程：上一個 Step 完成後開始',value='previous',emoji='➡️'),
   discord.SelectOption(label='等待指定 Step 全部完成',description='可選一個或多個前置 Step',value='dependencies',emoji='🔗')
  ])
 async def choose(self,i,select):
  mode=select.values[0]
  if mode=='immediate':return await i.response.send_message('流程位置：**立即啟動**\n接著設定未確認收到提醒：',view=StepUnacceptedView(self.c,self.t,self.g,self.u,'immediate',[],self.insert_before),ephemeral=True)
  ss=await self.c.steps(self.t['task_id'])
  if not ss:return await i.response.send_message('目前尚無其他 Step，第一個 Step 會直接啟動。\n接著設定未確認收到提醒：',view=StepUnacceptedView(self.c,self.t,self.g,self.u,'immediate',[],self.insert_before),ephemeral=True)
  if mode=='previous':
   prev=ss[-1]
   return await i.response.send_message(f"流程位置：**接在 Step {prev['step_order']}｜{prev['title']} 後**\n接著設定未確認收到提醒：",view=StepUnacceptedView(self.c,self.t,self.g,self.u,'dependencies',[int(prev['step_id'])],self.insert_before),ephemeral=True)
  await i.response.send_message('選擇前置 Step；可複選，全部完成後才啟動：',view=CreateDepView(self.c,self.t,self.g,self.u,ss,self.insert_before),ephemeral=True)

class US(discord.ui.UserSelect):
 def __init__(self,c,t,g):super().__init__(placeholder='選本步驟負責人');self.c=c;self.t=t;self.g=g
 async def callback(self,i):
  u=self.values[0]
  if getattr(u,'bot',False):return await i.response.send_message('不能指派給 Bot。',ephemeral=True)
  ss=await self.c.steps(self.t['task_id']);await i.response.send_message(f'負責組別：{self.g}｜負責人：{u.mention}\n📍 選擇新 Step 的顯示位置：',view=CreatePositionView(self.c,self.t,self.g,u.id,ss),ephemeral=True)
class UV(discord.ui.View):
 def __init__(self,c,t,g):super().__init__(timeout=180);self.add_item(US(c,t,g))
class GS(discord.ui.Select):
 def __init__(self,c,t,o):super().__init__(placeholder='選本步驟負責組別',options=o[:25]);self.c=c;self.t=t
 async def callback(self,i):await i.response.send_message('接著選負責人：',view=UV(self.c,self.t,self.values[0]),ephemeral=True)
class GV(discord.ui.View):
 def __init__(self,c,t,o):super().__init__(timeout=180);self.add_item(GS(c,t,o))
class WV(discord.ui.View):
 def __init__(self,c):super().__init__(timeout=None);self.c=c
 @discord.ui.button(label='確認收到本階段',emoji='✅',style=discord.ButtonStyle.primary,custom_id='wf:a')
 async def a(self,i,b):await self.c.accept_card(i)
 @discord.ui.button(label='提交本階段',emoji='📤',style=discord.ButtonStyle.success,custom_id='wf:s')
 async def s(self,i,b):await self.c.submit_card(i)
class WorkflowSubmitOnlyView(discord.ui.View):
 def __init__(self,c):super().__init__(timeout=None);self.c=c
 @discord.ui.button(label='提交本階段',emoji='📤',style=discord.ButtonStyle.success,custom_id='wf:s_after_accept')
 async def s(self,i,b):
  try:await self.c.submit_card(i)
  except Exception as e:
   logging.exception('workflow submit-only button failed')
   try:
    if i.response.is_done():await i.followup.send(f'❌ 提交失敗：{type(e).__name__}: {e}',ephemeral=True)
    else:await i.response.send_message(f'❌ 提交失敗：{type(e).__name__}: {e}',ephemeral=True)
   except Exception:pass

class Manage(discord.ui.View):
 def __init__(self,c):super().__init__(timeout=None);self.c=c
 @discord.ui.button(label='新增步驟',emoji='➕',style=discord.ButtonStyle.secondary,custom_id='wf:add')
 async def add(self,i,b):await self.c.start_add(i)
 @discord.ui.button(label='編輯可調整步驟',emoji='✏️',style=discord.ButtonStyle.secondary,custom_id='wf:edit_future')
 async def edit_future(self,i,b):await self.c.start_edit_future(i)
 @discord.ui.button(label='編輯流程',emoji='🛠️',style=discord.ButtonStyle.secondary,custom_id='wf:edit_outer')
 async def edit_outer(self,i,b):await self.c.start_edit_outer(i)
class WorkflowOuterEditModal(discord.ui.Modal,title='編輯流程資料'):
 def __init__(self,c,t):
  super().__init__();self.c=c;self.t=t
  self.name=discord.ui.TextInput(label='流程名稱',default=t.get('title') or '',max_length=100)
  self.deadline=discord.ui.TextInput(label='最終期限',default=fmt(t.get('deadline_ts') or 0) if t.get('deadline_ts') else '',placeholder='YYYY-MM-DD HH:MM',required=False,max_length=32)
  self.desc=discord.ui.TextInput(label='流程說明',default=t.get('description') or '',style=discord.TextStyle.paragraph,required=False,max_length=1000)
  for x in (self.name,self.deadline,self.desc):self.add_item(x)
 async def on_submit(self,i):
  if not i.response.is_done():await i.response.defer(ephemeral=True)
  try:
   raw=str(self.deadline.value or '').strip();deadline=dt(raw) if raw else 0
   await self.c.update_outer(i,self.t,str(self.name.value).strip(),deadline,str(self.desc.value or '').strip())
  except ValueError as e:await i.followup.send(f'❌ {e}',ephemeral=True)
  except Exception as e:
   logging.exception('workflow outer edit modal failed');await i.followup.send(f'❌ 流程資料更新失敗：{type(e).__name__}: {e}',ephemeral=True)

class FutureStepEditSelect(discord.ui.Select):
 def __init__(self,c,t,steps):
  opts=[discord.SelectOption(label=f"Step {s['step_order']}｜{s['title']}"[:100],value=str(s['step_id']),description=f"{s.get('group_name') or '未設定'}｜負責人 ID {s.get('assignee_id') or 0}"[:100]) for s in steps[:25]]
  super().__init__(placeholder='選擇要編輯的尚未開始 Step',min_values=1,max_values=1,options=opts);self.c=c;self.t=t
 async def callback(self,i):
  s=await self.c.step_by_id(int(self.values[0]))
  if not s:return await i.response.send_message('找不到該步驟。',ephemeral=True)
  await i.response.send_message(f"✏️ 編輯 Step {s['step_order']}：**{s['title']}**\n先選擇要修改的項目：",view=FutureStepEditActions(self.c,self.t,s),ephemeral=True)

class FutureStepEditSelectView(discord.ui.View):
 def __init__(self,c,t,steps):super().__init__(timeout=180);self.add_item(FutureStepEditSelect(c,t,steps))

class FutureStepEditActions(discord.ui.View):
 def __init__(self,c,t,s):super().__init__(timeout=180);self.c=c;self.t=t;self.s=s
 @discord.ui.button(label='內容/期限',emoji='📝',style=discord.ButtonStyle.primary)
 async def content(self,i,b):await i.response.send_modal(FutureStepContentModal(self.c,self.t,self.s))
 @discord.ui.button(label='負責組別',emoji='🏷️',style=discord.ButtonStyle.secondary)
 async def group(self,i,b):
  o=await self.c.tc()._category_options();await i.response.send_message('選擇新的負責組別：',view=FutureStepGroupView(self.c,self.t,self.s,o),ephemeral=True)
 @discord.ui.button(label='負責人',emoji='👤',style=discord.ButtonStyle.secondary)
 async def assignee(self,i,b):await i.response.send_message('選擇新的負責人：',view=FutureStepAssigneeView(self.c,self.t,self.s),ephemeral=True)
 @discord.ui.button(label='提醒設定',emoji='🔔',style=discord.ButtonStyle.secondary)
 async def reminder(self,i,b):await i.response.send_message('選擇新的提醒方式：',view=FutureStepReminderView(self.c,self.t,self.s),ephemeral=True)
 @discord.ui.button(label='流程設計器',emoji='🌳',style=discord.ButtonStyle.secondary)
 async def designer(self,i,b):await self.c.open_designer(i,self.t,self.s)
 @discord.ui.button(label='刪除此步驟',emoji='🗑️',style=discord.ButtonStyle.danger)
 async def delete_step(self,i,b):await self.c.start_delete_step(i,self.t,self.s)

class FutureStepContentModal(discord.ui.Modal,title='編輯尚未確認收到步驟'):
 def __init__(self,c,t,s):
  super().__init__();self.c=c;self.t=t;self.s=s
  self.name=discord.ui.TextInput(label='步驟名稱',default=s.get('title') or '',max_length=100)
  self.deadline=discord.ui.TextInput(label='步驟期限（可留空）',placeholder='格式 YYYY-MM-DD HH:MM，例如 2026-09-24 23:59；可留空',default=fmt(s.get('deadline_ts') or 0) if s.get('deadline_ts') else '',required=False,max_length=32)
  self.desc=discord.ui.TextInput(label='步驟說明（可留空）',default=s.get('description') or '',style=discord.TextStyle.paragraph,required=False,max_length=800)
  for x in (self.name,self.deadline,self.desc):self.add_item(x)
 async def on_submit(self,i):
  # Modal 一提交就先 ACK，連日期解析與狀態重查都放到 defer 後。
  try:
   if not i.response.is_done():await i.response.defer(ephemeral=True)
   raw=str(self.deadline.value or '').strip()
   try:
    deadline=0
    if raw:
     parsed=None
     for pattern in ('%Y-%m-%d %H:%M','%Y/%m/%d %H:%M','%Y-%m-%d %H:%M:%S'):
      try:
       parsed=datetime.strptime(raw,pattern).replace(tzinfo=TW);break
      except ValueError:pass
     if parsed is None:raise ValueError('時間格式錯誤，請使用 YYYY-MM-DD HH:MM，例如 2026-09-24 23:59。')
     deadline=int(parsed.timestamp())
   except ValueError as e:return await i.followup.send(f'❌ {e}',ephemeral=True)
   await self.c.update_future_step(
    i,self.t,self.s,
    title=str(self.name.value).strip(),
    description=str(self.desc.value or '').strip(),
    deadline_ts=deadline
   )
  except Exception as e:
   logging.exception('workflow content modal submit failed')
   try:
    if i.response.is_done():await i.followup.send(f'❌ 內容編輯失敗：{type(e).__name__}: {e}',ephemeral=True)
    else:await i.response.send_message(f'❌ 內容編輯失敗：{type(e).__name__}: {e}',ephemeral=True)
   except Exception:logging.exception('workflow content modal error response failed')
 async def on_error(self,i,error):
  logging.exception('workflow content modal uncaught error',exc_info=error)
  try:
   msg=f'❌ 內容編輯發生未預期錯誤：{type(error).__name__}: {error}'
   if i.response.is_done():await i.followup.send(msg,ephemeral=True)
   else:await i.response.send_message(msg,ephemeral=True)
  except Exception:pass

class FutureStepGroupSelect(discord.ui.Select):
 def __init__(self,c,t,s,options):super().__init__(placeholder='選擇新的負責組別',min_values=1,max_values=1,options=options[:25]);self.c=c;self.t=t;self.s=s
 async def callback(self,i):await self.c.update_future_step(i,self.t,self.s,group_name=self.values[0])
class FutureStepGroupView(discord.ui.View):
 def __init__(self,c,t,s,options):super().__init__(timeout=180);self.add_item(FutureStepGroupSelect(c,t,s,options))

class FutureStepAssigneeSelect(discord.ui.UserSelect):
 def __init__(self,c,t,s):super().__init__(placeholder='選擇新的負責人',min_values=1,max_values=1);self.c=c;self.t=t;self.s=s
 async def callback(self,i):
  u=self.values[0]
  if getattr(u,'bot',False):return await i.response.send_message('不能把步驟指派給 Bot。',ephemeral=True)
  await self.c.update_future_step(i,self.t,self.s,assignee_id=int(u.id))
class FutureStepAssigneeView(discord.ui.View):
 def __init__(self,c,t,s):super().__init__(timeout=180);self.add_item(FutureStepAssigneeSelect(c,t,s))

class InsertBeforeSelect(discord.ui.Select):
 def __init__(self,c,t,s,targets):
  opts=[discord.SelectOption(label=f"插入 Step {x['step_order']}｜{x['title']}"[:100],value=str(x['step_id'])) for x in targets[:25]]
  super().__init__(placeholder='選擇要插入到哪個 Step 前面',min_values=1,max_values=1,options=opts);self.c=c;self.t=t;self.s=s
 async def callback(self,i):await self.c.insert_step_before(i,self.t,self.s,int(self.values[0]))
class InsertBeforeView(discord.ui.View):
 def __init__(self,c,t,s,targets):super().__init__(timeout=180);self.add_item(InsertBeforeSelect(c,t,s,targets))

class DependencySelect(discord.ui.Select):
 def __init__(self,c,t,s,options):
  opts=[discord.SelectOption(label=f"Step {x['step_order']}｜{x['title']}"[:100],value=str(x['step_id'])) for x in options[:25]]
  super().__init__(placeholder='選擇必須先完成的 Step（可複選）',min_values=1,max_values=min(25,len(opts)),options=opts);self.c=c;self.t=t;self.s=s
 async def callback(self,i):await self.c.set_dependencies(i,self.t,self.s,[int(x) for x in self.values])
class DependencyView(discord.ui.View):
 def __init__(self,c,t,s,options):super().__init__(timeout=180);self.add_item(DependencySelect(c,t,s,options))
class ActivationModeView(discord.ui.View):
 def __init__(self,c,t,s):super().__init__(timeout=180);self.c=c;self.t=t;self.s=s
 @discord.ui.button(label='立即啟動',emoji='▶️',style=discord.ButtonStyle.success)
 async def immediate(self,i,b):await self.c.set_immediate(i,self.t,self.s)
 @discord.ui.button(label='等待指定 Step 完成',emoji='🔗',style=discord.ButtonStyle.primary)
 async def dependencies(self,i,b):
  ss=await self.c.steps(self.t['task_id']);opts=[x for x in ss if x['step_id']!=self.s['step_id']]
  if not opts:return await i.response.send_message('目前沒有其他 Step 可作為前置條件。',ephemeral=True)
  await i.response.send_message('選擇前置工作；全部完成後自動啟動：',view=DependencyView(self.c,self.t,self.s,opts),ephemeral=True)

class DesignerEditView(discord.ui.View):
 def __init__(self,c,t,s):
  super().__init__(timeout=180);self.c=c;self.t=t;self.s=s
  self.add_item(DesignerModeSelect(c,t,s))
class DesignerModeSelect(discord.ui.Select):
 def __init__(self,c,t,s):
  opts=[
   discord.SelectOption(label='立即啟動',description='可與其他已啟動 Step 平行進行',value='immediate',emoji='▶️'),
   discord.SelectOption(label='接在上一個 Step 後',description='依目前顯示順序，等待上一個 Step',value='previous',emoji='➡️'),
   discord.SelectOption(label='等待指定 Step 全部完成',description='自行選擇一個或多個前置 Step',value='dependencies',emoji='🔗')
  ]
  super().__init__(placeholder='選擇流程位置 / 啟動方式',min_values=1,max_values=1,options=opts);self.c=c;self.t=t;self.s=s
 async def callback(self,i):
  mode=self.values[0];ss=await self.c.steps(self.t['task_id'])
  if mode=='immediate':return await self.c.set_immediate(i,self.t,self.s)
  if mode=='previous':
   prior=[x for x in ss if int(x['step_order'])<int(self.s['step_order'])]
   if not prior:return await i.response.send_message('這已經是第一個 Step，沒有上一個 Step；可改用「立即啟動」。',ephemeral=True)
   return await self.c.set_dependencies(i,self.t,self.s,[int(prior[-1]['step_id'])])
  opts=[x for x in ss if x['step_id']!=self.s['step_id']]
  if not opts:return await i.response.send_message('目前沒有其他 Step 可作為前置條件。',ephemeral=True)
  await i.response.send_message('選擇前置 Step；全部完成後才會啟動：',view=DependencyView(self.c,self.t,self.s,opts),ephemeral=True)

class DeleteStepConfirmView(discord.ui.View):
 def __init__(self,c,t,s):super().__init__(timeout=120);self.c=c;self.t=t;self.s=s
 @discord.ui.button(label='確認刪除此 Step',emoji='🗑️',style=discord.ButtonStyle.danger)
 async def yes(self,i,b):await self.c.delete_unstarted_step(i,self.t,self.s)
 @discord.ui.button(label='取消',style=discord.ButtonStyle.secondary)
 async def no(self,i,b):
  for x in self.children:x.disabled=True
  await i.response.edit_message(content='已取消刪除。',view=self)

class FutureStepReminderView(discord.ui.View):
 def __init__(self,c,t,s):super().__init__(timeout=180);self.c=c;self.t=t;self.s=s
 @discord.ui.button(label='截止前提醒',emoji='⏰',style=discord.ButtonStyle.primary)
 async def deadline(self,i,b):await i.response.send_modal(FutureStepReminderModal(self.c,self.t,self.s,'deadline'))
 @discord.ui.button(label='定期提醒',emoji='🔁',style=discord.ButtonStyle.secondary)
 async def recurring(self,i,b):await i.response.send_modal(FutureStepReminderModal(self.c,self.t,self.s,'recurring'))
 @discord.ui.button(label='不提醒',emoji='🔕',style=discord.ButtonStyle.secondary)
 async def none(self,i,b):await self.c.update_future_step(i,self.t,self.s,reminder_mode='none',reminder_before_json='[]',reminder_interval_seconds=0)

class FutureStepReminderModal(discord.ui.Modal,title='修改步驟提醒'):
 def __init__(self,c,t,s,mode):
  super().__init__();self.c=c;self.t=t;self.s=s;self.mode=mode
  current=''
  if mode=='recurring':
   sec=int(s.get('reminder_interval_seconds') or 0)
   if sec:current=f"{sec//86400}d" if sec%86400==0 else (f"{sec//3600}h" if sec%3600==0 else f"{sec//60}m")
  else:
   try:
    vals=json.loads(s.get('reminder_before_json') or '[]')
    current=','.join(f"{int(v)//86400}d" if int(v)%86400==0 else (f"{int(v)//3600}h" if int(v)%3600==0 else f"{int(v)//60}m") for v in vals)
   except Exception:current=''
  self.value=discord.ui.TextInput(
   label='截止前多久提醒（可多筆）' if mode=='deadline' else '每隔多久提醒一次',
   placeholder='例如 7d,1d,6h,30m' if mode=='deadline' else '例如 14d、3天、12小時',
   default=current,required=True,max_length=160
  );self.add_item(self.value)
 async def on_submit(self,i):
  if not i.response.is_done():await i.response.defer(ephemeral=True)
  try:
   vals=parse_reminder_values(str(self.value.value),self.mode=='deadline')
   if self.mode=='recurring' and vals[0]<3600:raise ValueError('定期提醒最低 1 小時。')
   if self.mode=='deadline':
    await self.c.update_future_step(i,self.t,self.s,reminder_mode='deadline',reminder_before_json=json.dumps(vals),reminder_interval_seconds=0)
   else:
    await self.c.update_future_step(i,self.t,self.s,reminder_mode='recurring',reminder_before_json='[]',reminder_interval_seconds=int(vals[0]))
  except ValueError as e:await i.followup.send(f'❌ {e}',ephemeral=True)
  except Exception as e:
   logging.exception('workflow reminder edit failed')
   await i.followup.send(f'❌ 提醒設定更新失敗：{type(e).__name__}: {e}',ephemeral=True)
 async def on_error(self,i,error):
  logging.exception('workflow reminder modal uncaught error',exc_info=error)
  try:
   msg=f'❌ 提醒設定發生錯誤：{type(error).__name__}: {error}'
   if i.response.is_done():await i.followup.send(msg,ephemeral=True)
   else:await i.response.send_message(msg,ephemeral=True)
  except Exception:pass

class Review(discord.ui.View):
 def __init__(self,c):super().__init__(timeout=None);self.c=c
 @discord.ui.button(label='驗收本階段',emoji='✅',style=discord.ButtonStyle.success,custom_id='wf:ok')
 async def ok(self,i,b):await self.c.approve_card(i)
 @discord.ui.button(label='退回本階段',emoji='↩️',style=discord.ButtonStyle.danger,custom_id='wf:no')
 async def no(self,i,b):await i.response.send_modal(Reject(self.c,i.channel.id,i.message.id))
class Reject(discord.ui.Modal,title='退回目前步驟'):
 r=discord.ui.TextInput(label='退回原因',style=discord.TextStyle.paragraph)
 def __init__(self,c,tid,mid):super().__init__();self.c=c;self.tid=tid;self.mid=mid
 async def on_submit(self,i):await self.c.reject_card(i,self.tid,self.mid,str(self.r.value))
class TaskWorkflow(commands.Cog):
 def __init__(self,bot):
  self.bot=bot;self._pending_step_edit_notifications={};self.watcher.start()

 def wake_watcher(self):
  if self.watcher.is_running():self.watcher.restart()
 async def cog_load(self):await self.db();self.bot.add_view(WV(self));self.bot.add_view(WorkflowSubmitOnlyView(self));self.bot.add_view(Review(self));self.bot.add_view(Manage(self))
 def cog_unload(self):self.watcher.cancel()
 def tc(self):return self.bot.get_cog('Task')
 async def sync_outer_status_tag(self,t,status):
  try:
   tc=self.tc()
   if not tc:return
   th=await tc._task_thread(t)
   await tc._set_status_tag(th,status)
  except Exception:logging.exception('workflow status tag sync failed')
 async def db(self):
  async with aiosqlite.connect(DB_PATH) as d:
   c=await d.execute("PRAGMA table_info(club_tasks)");cols={r[1] for r in await c.fetchall()}
   if 'workflow_control_message_id' not in cols:await d.execute("ALTER TABLE club_tasks ADD COLUMN workflow_control_message_id INTEGER NOT NULL DEFAULT 0")
   await d.execute("CREATE TABLE IF NOT EXISTS club_task_steps(step_id INTEGER PRIMARY KEY AUTOINCREMENT,task_id INTEGER,step_order INTEGER,title TEXT,description TEXT DEFAULT '',group_name TEXT DEFAULT '',assignee_id INTEGER,deadline_ts INTEGER DEFAULT 0,status TEXT DEFAULT 'pending',reminder_mode TEXT DEFAULT 'deadline',reminder_before_json TEXT DEFAULT '[86400]',reminder_interval_seconds INTEGER DEFAULT 0,reminder_anchor_ts INTEGER DEFAULT 0,reminder_last_sent_ts INTEGER DEFAULT 0,accepted_ts INTEGER DEFAULT 0,submitted_ts INTEGER DEFAULT 0,completed_ts INTEGER DEFAULT 0,reviewed_by INTEGER DEFAULT 0,review_note TEXT DEFAULT '',created_ts INTEGER DEFAULT 0,updated_ts INTEGER DEFAULT 0,UNIQUE(task_id,step_order))")
   c=await d.execute("PRAGMA table_info(club_task_steps)");sc={r[1] for r in await c.fetchall()}
   if 'activation_mode' not in sc:await d.execute("ALTER TABLE club_task_steps ADD COLUMN activation_mode TEXT NOT NULL DEFAULT 'linear'")
   if 'dependencies_json' not in sc:await d.execute("ALTER TABLE club_task_steps ADD COLUMN dependencies_json TEXT NOT NULL DEFAULT '[]'")
   if 'card_message_id' not in sc:await d.execute("ALTER TABLE club_task_steps ADD COLUMN card_message_id INTEGER NOT NULL DEFAULT 0")
   if 'unaccepted_reminder_seconds' not in sc:await d.execute("ALTER TABLE club_task_steps ADD COLUMN unaccepted_reminder_seconds INTEGER NOT NULL DEFAULT 0")
   if 'unaccepted_reminder_sent' not in sc:await d.execute("ALTER TABLE club_task_steps ADD COLUMN unaccepted_reminder_sent INTEGER NOT NULL DEFAULT 0")
   await d.execute("CREATE TABLE IF NOT EXISTS task_workflow_history(id INTEGER PRIMARY KEY AUTOINCREMENT,task_id INTEGER,step_id INTEGER,action TEXT,detail TEXT,actor_id INTEGER,created_ts INTEGER)");await d.execute("CREATE TABLE IF NOT EXISTS workflow_reminder_events(id INTEGER PRIMARY KEY AUTOINCREMENT,step_id INTEGER,reminder_key TEXT,sent_ts INTEGER DEFAULT 0,UNIQUE(step_id,reminder_key))");await d.commit()
 async def public(self,t,msg,view=None,control=False):
  try:
   th=await self.tc()._task_thread(t)
   if control:
    mid=int(t.get('workflow_control_message_id') or 0)
    if mid:
     try:m=await th.fetch_message(mid);await m.edit(view=None)
     except Exception:pass
   sent=await th.send(msg,view=view,allowed_mentions=discord.AllowedMentions(users=True,roles=False,everyone=False))
   if control:
    async with aiosqlite.connect(DB_PATH) as d:await d.execute('UPDATE club_tasks SET workflow_control_message_id=? WHERE task_id=?',(sent.id,t['task_id']));await d.commit()
    t['workflow_control_message_id']=sent.id
   return sent
  except Exception:logging.exception('workflow public failed')
 async def clear_dynamic(self,t):
  try:
   th=await self.tc()._task_thread(t);mid=int(t.get('workflow_control_message_id') or 0)
   if mid:
    try:m=await th.fetch_message(mid);await m.edit(view=None)
    except Exception:pass
   async with aiosqlite.connect(DB_PATH) as d:await d.execute('UPDATE club_tasks SET workflow_control_message_id=0 WHERE task_id=?',(t['task_id'],));await d.commit()
  except Exception:logging.exception('workflow clear dynamic failed')
 async def clear_all_views(self,t):
  try:
   th=await self.tc()._task_thread(t)
   try:m=await th.fetch_message(int(t['starter_message_id']));await m.edit(view=None)
   except Exception:pass
   await self.clear_dynamic(t)
   async for m in th.history(limit=None):
    if self.bot.user and m.author.id==self.bot.user.id and getattr(m,'components',None):
     try:await m.edit(view=None)
     except Exception:pass
   async with aiosqlite.connect(DB_PATH) as d:
    await d.execute("UPDATE club_task_steps SET card_message_id=0 WHERE task_id=?",(t['task_id'],))
    await d.execute("UPDATE club_tasks SET workflow_control_message_id=0 WHERE task_id=?",(t['task_id'],));await d.commit()
  except Exception:logging.exception('workflow clear all views failed')
 def workflow_link(self,t):
  gid=int(t.get('guild_id') or 0);tid=int(t.get('thread_id') or 0)
  return f"https://discord.com/channels/{gid}/{tid}" if gid and tid else ""
 async def send_initial_step_dm(self,t,s):
  try:
   deadline=fmt(s.get('deadline_ts') or 0);r=self.reminder_label(s)
   await self.dm(t,s,f"▶️ 流程任務進入你的階段｜**{t['title']}**\nStep {s['step_order']}：**{s['title']}**\n負責組別：{s['group_name']}\n工作內容：{s.get('description') or '未設定'}\n階段期限：{deadline}\n提醒：{r}\n請至任務貼文確認收到。")
   return True
  except Exception:logging.exception('send initial workflow step dm failed');return False
 async def dm(self,t,s,msg):
  try:
   u=self.bot.get_user(int(s['assignee_id'])) or await self.bot.fetch_user(int(s['assignee_id']))
   link=self.workflow_link(t)
   body=msg + (f"\n🔗 前往任務貼文：{link}" if link else "")
   if '`!tasks`' not in body:body+="\n\n私訊我輸入 `!tasks` 可查看全部未完成工作。"
   await send_audited_dm(self.bot, u, body)
   return True
  except Exception:
   logging.exception('workflow dm failed')
   return False
 async def start_create(self,i):o=await self.tc()._category_options();await i.response.send_message('🔄 建立流程任務｜先選外層分類：',view=CatV(self,o),ephemeral=True)
 async def task(self,tid):
  async with aiosqlite.connect(DB_PATH) as d:d.row_factory=aiosqlite.Row;c=await d.execute("SELECT * FROM club_tasks WHERE thread_id=? AND task_type='workflow'",(int(tid),));r=await c.fetchone();return dict(r) if r else None
 async def steps(self,id):
  async with aiosqlite.connect(DB_PATH) as d:d.row_factory=aiosqlite.Row;c=await d.execute('SELECT * FROM club_task_steps WHERE task_id=? ORDER BY step_order',(id,));return [dict(r) for r in await c.fetchall()]
 async def step_by_card(self,mid):
  async with aiosqlite.connect(DB_PATH) as d:d.row_factory=aiosqlite.Row;c=await d.execute('SELECT * FROM club_task_steps WHERE card_message_id=?',(int(mid),));r=await c.fetchone();return dict(r) if r else None
 def dep_ids(self,s):
  try:return [int(x) for x in json.loads(s.get('dependencies_json') or '[]')]
  except:return []
 async def deps_done(self,s):
  ids=self.dep_ids(s)
  if not ids:return True
  async with aiosqlite.connect(DB_PATH) as d:
   q=','.join('?' for _ in ids);c=await d.execute(f"SELECT COUNT(*) FROM club_task_steps WHERE step_id IN ({q}) AND status='completed'",ids);n=(await c.fetchone())[0]
  return n==len(ids)
 async def activate_step(self,t,s,heading='▶️ **流程階段已啟動**'):
  fresh=await self.step_by_id(s['step_id'])
  if not fresh or int(fresh.get('card_message_id') or 0)>0 or fresh['status']=='completed':return
  async with aiosqlite.connect(DB_PATH) as d:
   await d.execute("UPDATE club_task_steps SET status='pending',reminder_anchor_ts=?,updated_ts=? WHERE step_id=?",(now(),now(),fresh['step_id']))
   await d.execute("UPDATE club_tasks SET status='in_progress',completed_ts=0,archived_ts=0 WHERE task_id=?",(t['task_id'],));await d.commit()
  self.wake_watcher()
  await self.sync_outer_status_tag(t,'in_progress');await self.announce_step(t,await self.step_by_id(fresh['step_id']),heading)
 async def activate_ready(self,t):
  for s in await self.steps(t['task_id']):
   if s['status']!='waiting' or int(s.get('card_message_id') or 0)>0:continue
   if (s.get('activation_mode')=='immediate') or (s.get('activation_mode')=='dependencies' and await self.deps_done(s)):await self.activate_step(t,s,'▶️ **前置工作完成，階段已啟動**')
 async def current(self,t):
  sid=int(t.get('current_step_id') or 0)
  if not sid:return None
  async with aiosqlite.connect(DB_PATH) as d:d.row_factory=aiosqlite.Row;c=await d.execute('SELECT * FROM club_task_steps WHERE step_id=?',(sid,));r=await c.fetchone();return dict(r) if r else None
 def reminder_label(self,x):
  mode=x.get('reminder_mode') or 'deadline'
  if mode=='none':return '不提醒'
  if mode=='recurring':
   sec=int(x.get('reminder_interval_seconds') or 0);return f"每 {sec//86400} 天" if sec and sec%86400==0 else (f"每 {sec//3600} 小時" if sec else '定期提醒')
  try:vals=json.loads(x.get('reminder_before_json') or '[86400]')
  except:vals=[86400]
  parts=[]
  for sec in vals:
   sec=int(sec);parts.append(f'{sec//86400}天前' if sec%86400==0 else (f'{sec//3600}小時前' if sec%3600==0 else f'{sec//60}分鐘前'))
  return '、'.join(parts)
 def render_step_card(self,t,x,heading='▶️ **流程階段已啟動**'):
  deadline=fmt(x.get('deadline_ts') or 0)
  reminder=self.reminder_label(x)
  late=bool(x.get('deadline_ts') and int(x['deadline_ts'])<=now())
  warn=f"\n⚠️ 此階段在正式啟動前期限已過。<@{t['creator_id']}> 請重新設定期限；不會直接歸責目前負責人。" if late else ''
  return (
   f"{heading}\n"
   f"Step {x['step_order']}：**{x['title']}**\n"
   f"負責組別：**{x['group_name']}**\n"
   f"負責人：<@{x['assignee_id']}>\n"
   f"工作內容：{x.get('description') or '未設定'}\n"
   f"階段期限：**{deadline}**\n"
   f"提醒：**{reminder}**\n"
   f"請負責人確認收到。{warn}"
  )

 async def announce_step(self,t,x,heading='▶️ **流程階段已啟動**'):
  deadline=fmt(x.get('deadline_ts') or 0);r=self.reminder_label(x)
  card=await self.public(t,self.render_step_card(t,x,heading),view=WV(self),control=False)
  if card:
   async with aiosqlite.connect(DB_PATH) as d:await d.execute('UPDATE club_task_steps SET card_message_id=? WHERE step_id=?',(card.id,x['step_id']));await d.commit()
  await self.send_initial_step_dm(t,x)
 async def content(self,t):
  ss=await self.steps(t['task_id'])
  active=[x for x in ss if int(x.get('card_message_id') or 0)>0 and x['status'] in ('pending','in_progress','rejected','pending_review')]
  by_id={int(x['step_id']):x for x in ss}
  L=[f"🔄 **流程任務：{t['title']}**",f"**外層分類**：{t['category_tag_name']}",f"**最終期限**：{fmt(t['deadline_ts'])}",f"**流程進度**：{sum(x['status']=='completed' for x in ss)}/{len(ss)}",f"**流程說明**：{t['description']}"]
  if active:
   L+=['',f"▶️ **目前進行中：{len(active)} 項**"]
   for x in active:L.append(f"• Step {x['step_order']}｜{x['title']}｜{x['group_name']}｜<@{x['assignee_id']}>｜{x['status']}")
  if ss:
   L+=['',await self.workflow_tree_text(t),'','**📋 Step 明細**']
   for x in ss:
    icon='✅' if x['status']=='completed' else ('▶️' if x in active else '⏳')
    deps=self.dep_ids(x)
    if not deps:activation='立即啟動'
    else:
     labels=[]
     for did in deps:
      z=by_id.get(int(did));labels.append(f"Step {z['step_order']}" if z else f"StepID {did}")
     activation='等待：'+' + '.join(labels)+(' **全部完成**' if len(labels)>1 else '')
    L.append(f"{icon} **Step {x['step_order']}｜{x['title']}**")
    L.append(f"　{x['group_name']}｜<@{x['assignee_id']}>")
    L.append(f"　工作內容：{x.get('description') or '未設定'}")
    L.append(f"　{activation}")
  return '\n'.join(L)

 async def sync(self,t,review=False):th=await self.tc()._task_thread(t);m=await th.fetch_message(t['starter_message_id']);await m.edit(content=await self.content(t),view=Manage(self))
 async def create(self,gid,cid,title,cat,deadline,desc):
  tc=self.tc();f=await tc._forum(force_refresh=True);st=await tc._status_tags(f);ct=await tc._category_tag(f,cat);res=await f.create_thread(name=f"【{ct.name}｜流程】{title}"[:100],content='建立中…',applied_tags=[ct,st['pending']],view=Manage(self));
  async with aiosqlite.connect(DB_PATH) as d:await d.execute("INSERT INTO club_tasks(guild_id,forum_channel_id,thread_id,starter_message_id,title,description,deliverables,category_tag_name,assignee_id,creator_id,deadline_ts,status,created_ts,task_type,current_step_id,reminder_mode) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'workflow',0,'none')",(gid,f.id,res.thread.id,res.message.id,title,desc,'',ct.name,cid,cid,deadline,'pending',now()));await d.commit()
  t=await self.task(res.thread.id);await self.sync(t);return res.thread
 async def step_by_id(self,step_id):
  async with aiosqlite.connect(DB_PATH) as d:
   d.row_factory=aiosqlite.Row;c=await d.execute('SELECT * FROM club_task_steps WHERE step_id=?',(int(step_id),));r=await c.fetchone();return dict(r) if r else None

 async def start_edit_outer(self,i):
  t=await self.task(i.channel.id)
  if not t:return await i.response.send_message('這不是流程任務。',ephemeral=True)
  if i.user.id!=int(t['creator_id']) and not i.user.guild_permissions.manage_guild:return await i.response.send_message('只有建立流程的人或管理員可以編輯。',ephemeral=True)
  if t.get('status') in ('cancelled','completed'):return await i.response.send_message('已完成或已取消的流程不可直接編輯。',ephemeral=True)
  if any(x['status']=='pending_review' for x in await self.steps(t['task_id'])):return await i.response.send_message('流程已有 Step 提交驗收，待退回後才能再次編輯流程。',ephemeral=True)
  await i.response.send_modal(WorkflowOuterEditModal(self,t))

 async def update_outer(self,i,t,title,deadline,description):
  if any(x['status']=='pending_review' for x in await self.steps(t['task_id'])):
   return await i.followup.send('流程已有 Step 提交驗收，待退回後才能再次編輯流程。',ephemeral=True)
  old_title=t.get('title') or '';old_deadline=int(t.get('deadline_ts') or 0);old_desc=t.get('description') or ''
  async with aiosqlite.connect(DB_PATH) as d:
   cur=await d.execute('UPDATE club_tasks SET title=?,deadline_ts=?,description=? WHERE task_id=? AND task_type=?',(title,int(deadline or 0),description,t['task_id'],'workflow'))
   if cur.rowcount!=1:
    await d.rollback();return await i.followup.send('❌ 流程資料沒有成功寫入資料庫。',ephemeral=True)
   await d.commit()
  nt=await self.task(t['thread_id'])
  # 必須由 Workflow renderer 重畫，絕不呼叫一般任務 renderer。
  await self.sync(nt)
  changes=[]
  if old_title!=title:changes.append(f"名稱：{old_title} → {title}")
  if old_deadline!=int(deadline or 0):changes.append(f"最終期限：{fmt(old_deadline)} → {fmt(deadline)}")
  if old_desc!=description:changes.append('流程說明已更新')
  try:
   th=await self.tc()._task_thread(nt)
   if changes:await th.send('🛠️ **流程資料已更新**｜'+'；'.join(changes))
  except Exception:logging.exception('workflow outer edit public log failed')
  if changes:
   try:
    u=self.bot.get_user(int(nt['creator_id'])) or await self.bot.fetch_user(int(nt['creator_id']))
    await send_audited_dm(self.bot, u,
     f"✏️ 流程任務已更新｜**{nt['title']}**\n"
     + "\n".join(f"• {x}" for x in changes)
     + f"\n🔗 前往任務貼文：{self.workflow_link(nt)}"
    )
   except Exception:logging.exception('workflow outer edit DM failed')
  await i.followup.send('✅ 流程資料已更新，完整流程首文已同步重畫。',ephemeral=True)

 async def start_delete_step(self,i,t,s):
  fresh=await self.step_by_id(int(s['step_id']))
  if not fresh:return await i.response.send_message('找不到這個 Step。',ephemeral=True)
  if i.user.id!=int(t['creator_id']) and not i.user.guild_permissions.manage_guild:
   return await i.response.send_message('只有建立流程的人或管理員可以刪除 Step。',ephemeral=True)
  if not can_edit_workflow_step(fresh['status']):
   return await i.response.send_message('這個 Step 已確認收到、提交或完成，不能刪除。',ephemeral=True)

  # 若其他 Step 依賴它，拒絕直接刪除，避免悄悄改變流程邏輯。
  ss=await self.steps(t['task_id'])
  dependents=[x for x in ss if int(fresh['step_id']) in self.dep_ids(x)]
  if dependents:
   names='、'.join(f"Step {x['step_order']}｜{x['title']}" for x in dependents)
   return await i.response.send_message(
    f"⚠️ 目前不能刪除 **Step {fresh['step_order']}｜{fresh['title']}**。\\n"
    f"以下 Step 仍把它設為前置工作：{names}\\n"
    f"請先到這些 Step 的「流程設計器」移除前置關係，再回來刪除。",
    ephemeral=True
   )

  await i.response.send_message(
   f"⚠️ 確定刪除 **Step {fresh['step_order']}｜{fresh['title']}**？\\n"
   f"刪除後，後面的 Step 會自動重新編號；此操作不會修改其他 Step 的 dependency。",
   view=DeleteStepConfirmView(self,t,fresh),ephemeral=True
  )

 async def delete_unstarted_step(self,i,t,s):
  if not i.response.is_done():await i.response.defer(ephemeral=True)
  try:
   fresh=await self.step_by_id(int(s['step_id']))
   if not fresh:return await i.followup.send('這個 Step 已不存在。',ephemeral=True)
   if not can_edit_workflow_step(fresh['status']):
    return await i.followup.send('這個 Step 已開始或完成，不能刪除。',ephemeral=True)

   ss=await self.steps(t['task_id'])
   dependents=[x for x in ss if int(fresh['step_id']) in self.dep_ids(x)]
   if dependents:
    return await i.followup.send('刪除前請先移除其他 Step 對它的前置依賴。',ephemeral=True)

   # 若它已產生「尚未確認收到」的公開工作卡，先移除該卡片，避免留下可操作舊卡。
   mid=int(fresh.get('card_message_id') or 0)
   if mid:
    try:
     th=await self.tc()._task_thread(t);m=await th.fetch_message(mid);await m.delete()
    except Exception:logging.exception('delete workflow step card failed')

   async with aiosqlite.connect(DB_PATH) as d:
    await d.execute('DELETE FROM workflow_reminder_events WHERE step_id=?',(fresh['step_id'],))
    await d.execute('DELETE FROM club_task_steps WHERE step_id=?',(fresh['step_id'],))
    await d.commit()

   # 重新編號現存 Step；dependency 使用 step_id，因此不受編號改變影響。
   remain=await self.steps(t['task_id'])
   async with aiosqlite.connect(DB_PATH) as d:
    for x in remain:await d.execute('UPDATE club_task_steps SET step_order=? WHERE step_id=?',(-100000-int(x['step_id']),x['step_id']))
    for order,x in enumerate(remain,1):await d.execute('UPDATE club_task_steps SET step_order=? WHERE step_id=?',(order,x['step_id']))
    await d.commit()

   nt=await self.task(t['thread_id'])
   await self.sync(nt)
   try:
    th=await self.tc()._task_thread(nt)
    await th.send(f"🗑️ **流程 Step 已刪除**｜原 Step {fresh['step_order']}：**{fresh['title']}**")
   except Exception:logging.exception('workflow delete step public log failed')
   await i.followup.send(f"✅ 已刪除 **{fresh['title']}**，其餘 Step 已重新編號。",ephemeral=True)
  except Exception as e:
   logging.exception('delete workflow step failed')
   await i.followup.send(f'❌ 刪除 Step 失敗：{type(e).__name__}: {e}',ephemeral=True)

 async def start_edit_future(self,i):
  t=await self.task(i.channel.id)
  if not t:return await i.response.send_message('這不是流程任務。',ephemeral=True)
  if t.get('status')=='cancelled':return await i.response.send_message('這個流程任務已取消。',ephemeral=True)
  if i.user.id!=int(t['creator_id']) and not i.user.guild_permissions.manage_guild:return await i.response.send_message('只有建立任務者或管理員可以編輯流程。',ephemeral=True)
  ss=await self.steps(t['task_id'])
  editable=[x for x in ss if can_edit_workflow_step(x['status'])]
  if not editable:return await i.response.send_message('目前沒有尚未提交驗收、可編輯的步驟。',ephemeral=True)
  await i.response.send_message('選擇要編輯的尚未提交驗收 Step：',view=FutureStepEditSelectView(self,t,editable),ephemeral=True)

 async def refresh_step_card(self,t,s):
  """同步已啟動且尚未確認收到的公開工作卡；成功回傳 True。"""
  th=await self.tc()._task_thread(t);m=None;mid=int(s.get('card_message_id') or 0)
  if mid:
   try:
    candidate=await th.fetch_message(mid)
    ids=[getattr(c,'custom_id',None) for row in getattr(candidate,'components',[]) for c in getattr(row,'children',[])]
    if 'wf:a' in ids or 'wf:s' in ids:m=candidate
   except Exception:pass
  if m is None:
   async for candidate in th.history(limit=100):
    if not self.bot.user or candidate.author.id!=self.bot.user.id:continue
    ids=[getattr(c,'custom_id',None) for row in getattr(candidate,'components',[]) for c in getattr(row,'children',[])]
    if ('wf:a' in ids or 'wf:s' in ids) and f"Step {s['step_order']}" in (candidate.content or ''):
     m=candidate;break
  if m is None:
   logging.warning('active workflow card not found for step_id=%s',s.get('step_id'));return False
  await m.edit(content=self.render_step_card(t,s),view=WV(self))
  if int(m.id)!=mid:
   async with aiosqlite.connect(DB_PATH) as d:
    await d.execute('UPDATE club_task_steps SET card_message_id=? WHERE step_id=?',(m.id,s['step_id']));await d.commit()
   s['card_message_id']=m.id
  return True

 async def notify_step_edit(self,t,before,after):
  """彙整短時間內的多次欄位儲存，只通知目前進行中的 Step。"""
  if not should_notify_workflow_step_edit(t,after):return
  changes=[]
  if before.get('title')!=after.get('title'):changes.append(f"名稱：{before.get('title')} → {after.get('title')}")
  if int(before.get('deadline_ts') or 0)!=int(after.get('deadline_ts') or 0):changes.append(f"期限：{fmt(before.get('deadline_ts') or 0)} → {fmt(after.get('deadline_ts') or 0)}")
  if before.get('group_name')!=after.get('group_name'):changes.append(f"負責組別：{before.get('group_name')} → {after.get('group_name')}")
  if int(before.get('assignee_id') or 0)!=int(after.get('assignee_id') or 0):changes.append("負責人已調整")
  if before.get('description')!=after.get('description'):changes.append(f"工作內容：{after.get('description') or '未設定'}")
  if not changes:return
  key=(int(t['task_id']),int(after['step_id']))
  pending=self._pending_step_edit_notifications.get(key)
  if pending:
   pending['after']=after
   pending['changes'].extend(x for x in changes if x not in pending['changes'])
   pending['task_obj'].cancel()
  else:
   pending={'task':t,'task_obj':None,'before':before,'after':after,'changes':list(changes)}
   self._pending_step_edit_notifications[key]=pending
  pending['task_obj']=asyncio.create_task(self._flush_step_edit_notification(key))

 async def _flush_step_edit_notification(self,key):
  try:
   await asyncio.sleep(60)
   pending=self._pending_step_edit_notifications.get(key)
   if not pending:return
   t=pending['task'];after=pending['after'];changes=pending['changes']
   recipients=list(dict.fromkeys([int(after['assignee_id']),int(t['creator_id'])]))
   for recipient_id in recipients:
    try:
     u=self.bot.get_user(recipient_id) or await self.bot.fetch_user(recipient_id)
     await send_audited_dm(self.bot, u,
      f"✏️ 流程 Step 已更新｜**{t['title']}**\n"
      f"Step {after['step_order']}：**{after['title']}**\n"
      + "\n".join(f"• {x}" for x in changes)
      + f"\n🔗 前往任務貼文：{self.workflow_link(t)}"
      + "\n\n私訊我輸入 `!tasks` 可查看全部未完成工作。"
     )
    except Exception:logging.exception('workflow step edit DM failed recipient=%s',recipient_id)
  except asyncio.CancelledError:
   return
  finally:
   current=self._pending_step_edit_notifications.get(key)
   if current and current.get('task_obj') is asyncio.current_task():
    self._pending_step_edit_notifications.pop(key,None)

 async def update_future_step(self,i,t,s,**changes):
  if not i.response.is_done():await i.response.defer(ephemeral=True)
  try:
   fresh=await self.step_by_id(int(s['step_id']))
   if not fresh:return await i.followup.send('❌ 找不到這個 Step，可能已被刪除或重建。',ephemeral=True)
   if not can_edit_workflow_step(fresh['status']):
    return await i.followup.send('這個 Step 已確認收到或已進入提交流程，現在不能修改。',ephemeral=True)

   title=str(changes.get('title',fresh.get('title') or '')).strip()
   description=str(changes.get('description',fresh.get('description') or '')).strip()
   deadline_ts=int(changes.get('deadline_ts',fresh.get('deadline_ts') or 0) or 0)
   group_name=str(changes.get('group_name',fresh.get('group_name') or ''))
   assignee_id=int(changes.get('assignee_id',fresh.get('assignee_id') or 0) or 0)
   reminder_mode=str(changes.get('reminder_mode',fresh.get('reminder_mode') or 'deadline'))
   reminder_before_json=str(changes.get('reminder_before_json',fresh.get('reminder_before_json') or '[86400]'))
   reminder_interval_seconds=int(changes.get('reminder_interval_seconds',fresh.get('reminder_interval_seconds') or 0) or 0)

   if reminder_mode=='deadline' and not deadline_ts:
    return await i.followup.send('使用截止前提醒時，必須設定本步驟期限。',ephemeral=True)

   async with aiosqlite.connect(DB_PATH) as d:
    cur=await d.execute(
     """UPDATE club_task_steps
        SET title=?,description=?,deadline_ts=?,group_name=?,assignee_id=?,
            reminder_mode=?,reminder_before_json=?,reminder_interval_seconds=?,updated_ts=?
        WHERE step_id=?""",
     (title,description,deadline_ts,group_name,assignee_id,reminder_mode,
      reminder_before_json,reminder_interval_seconds,now(),int(fresh['step_id']))
    )
    if cur.rowcount!=1:
     await d.rollback()
     return await i.followup.send(f"❌ Step 更新失敗：資料庫實際更新筆數為 {cur.rowcount}。",ephemeral=True)
    await d.execute('DELETE FROM workflow_reminder_events WHERE step_id=?',(int(fresh['step_id']),))
    await d.commit()

   # Commit 後重新從 DB 讀取並驗證，避免「畫面說成功但實際沒寫入」。
   updated=await self.step_by_id(int(fresh['step_id']))
   if not updated:
    return await i.followup.send('❌ Step 更新後無法重新讀取資料，請檢查資料庫。',ephemeral=True)

   expected={
    'title':title,'description':description,'deadline_ts':deadline_ts,
    'group_name':group_name,'assignee_id':assignee_id,
    'reminder_mode':reminder_mode,'reminder_before_json':reminder_before_json,
    'reminder_interval_seconds':reminder_interval_seconds
   }
   mismatch=[]
   for k,v in expected.items():
    actual=updated.get(k)
    if k in ('deadline_ts','assignee_id','reminder_interval_seconds'):
     actual=int(actual or 0);v=int(v or 0)
    if actual!=v:mismatch.append(f"{k}: {actual!r} != {v!r}")
   if mismatch:
    logging.error('workflow step persistence verification failed step=%s mismatch=%s',fresh['step_id'],mismatch)
    return await i.followup.send('❌ 資料庫驗證失敗，修改沒有完整保存：\n'+'\n'.join(mismatch[:5]),ephemeral=True)

   nt=await self.task(int(t.get('thread_id') or i.channel.id))
   card_sync=True
   has_live_card=bool(int(updated.get('card_message_id') or 0)>0 or int(nt.get('current_step_id') or 0)==int(updated['step_id'])) if nt else False
   is_active=bool(has_live_card and can_edit_workflow_step(updated['status']))
   if nt and is_active:
    try:card_sync=await self.refresh_step_card(nt,updated)
    except Exception:
     card_sync=False;logging.exception('workflow active card sync failed after edit')
    updated=await self.step_by_id(int(updated['step_id']))
   if nt:
    await self.notify_step_edit(nt,fresh,updated)
   if is_active and not card_sync:
    await i.followup.send(
     f"⚠️ Step {updated['step_order']} 資料已保存，但公開工作卡同步失敗。\n"
     f"資料庫期限：**{fmt(updated['deadline_ts'])}**",
     ephemeral=True
    )
   else:
    await i.followup.send(
     f"✅ 已更新 Step {updated['step_order']}：**{updated['title']}**\n"
     f"期限：**{fmt(updated['deadline_ts'])}**"
     + ("\n公開工作卡：**已同步更新**" if is_active else "\n尚未啟動：未來啟動時會使用最新資料"),
     ephemeral=True
    )
   try:
    if nt:await self.sync(nt)
   except Exception:logging.exception('workflow step edit persisted but summary sync failed')
  except Exception as e:
   logging.exception('workflow step edit failed')
   await i.followup.send(f'❌ Step 更新失敗：{type(e).__name__}: {e}',ephemeral=True)

 async def open_designer(self,i,t,s):
  fresh=await self.step_by_id(s['step_id'])
  if not fresh:return await i.response.send_message('找不到這個 Step。',ephemeral=True)
  if not can_edit_workflow_step(fresh['status']):
   return await i.response.send_message('這個 Step 已確認收到或已進入驗收流程，不能再修改流程位置。',ephemeral=True)
  deps=self.dep_ids(fresh)
  ss=await self.steps(t['task_id'])
  names=[]
  for did in deps:
   x=next((z for z in ss if int(z['step_id'])==did),None)
   if x:names.append(f"Step {x['step_order']}｜{x['title']}")
  current='立即啟動' if fresh.get('activation_mode')=='immediate' else ('等待：'+(' + '.join(names) if names else '未設定')+' 全部完成')
  preview=await self.workflow_tree_text(t)
  await i.response.send_message(f"🌳 **流程設計器**\n正在編輯：**Step {fresh['step_order']}｜{fresh['title']}**\n目前設定：{current}\n\n{preview}\n\n選擇新的流程位置：",view=DesignerEditView(self,t,fresh),ephemeral=True)

 async def workflow_tree_text(self,t):
  """流程概覽：所有 Step 必須出現；單一依賴畫樹，複合依賴不畫誤導交叉線，但其後代仍繼續顯示。"""
  ss=await self.steps(t['task_id'])
  if not ss:return '目前尚未建立 Step。'
  children={int(x['step_id']):[] for x in ss};roots=[];complex_steps=[]
  for x in ss:
   deps=self.dep_ids(x)
   if not deps:roots.append(x)
   elif len(deps)==1 and int(deps[0]) in children:children[int(deps[0])].append(x)
   else:complex_steps.append(x)

  def icon(x):
   if x['status']=='completed':return '✅'
   if int(x.get('card_message_id') or 0)>0 and x['status'] in ('pending','in_progress','rejected','pending_review'):return '▶️'
   return '⏳'

  lines=['**🗺️ 流程概覽**'];shown=set()
  def walk(x,prefix='',last=True,depth=0):
   sid=int(x['step_id'])
   if sid in shown or depth>12:return
   shown.add(sid)
   branch='' if depth==0 else ('└─ ' if last else '├─ ')
   lines.append(f"{prefix}{branch}{icon(x)} Step {x['step_order']}｜{x['title']}")
   kids=children.get(sid,[])
   for idx,k in enumerate(kids):
    np=prefix+('   ' if depth==0 or last else '│  ')
    walk(k,np,idx==len(kids)-1,depth+1)

  # 先畫沒有前置工作的根節點。
  for idx,r in enumerate(roots):walk(r,'',idx==len(roots)-1,0)

  # 複合依賴節點本身不硬接到任一父節點，但必須當成新的概覽根，
  # 並繼續遞迴畫出它後面的單一依賴子孫。
  for x in complex_steps:
   if int(x['step_id']) not in shown:walk(x,'',True,0)

  # 最後安全網：任何因舊資料、循環/異常 dependency 沒被走訪的 Step 也必須列出。
  for x in ss:
   if int(x['step_id']) not in shown:
    lines.append(f"{icon(x)} Step {x['step_order']}｜{x['title']}")

  lines.append('※ 複合前置條件以 Step 明細為準')
  return '\n'.join(lines)

 async def start_insert_before(self,i,t,s):
  fresh=await self.step_by_id(s['step_id'])
  if not fresh or not can_edit_workflow_step(fresh['status']):
   return await i.response.send_message('這個 Step 已開始，不能再調整順序。',ephemeral=True)
  ss=await self.steps(t['task_id'])
  targets=[x for x in ss if x['step_id']!=fresh['step_id'] and can_edit_workflow_step(x['status'])]
  if not targets:return await i.response.send_message('目前沒有可插入的位置。',ephemeral=True)
  await i.response.send_message('選擇要插入到哪個 Step 前面：',view=InsertBeforeView(self,t,fresh,targets),ephemeral=True)

 async def insert_step_before(self,i,t,s,target_step_id):
  fresh=await self.step_by_id(s['step_id']);target=await self.step_by_id(target_step_id)
  if not fresh or not target:return await i.response.send_message('找不到要調整的 Step。',ephemeral=True)
  if not can_edit_workflow_step(fresh['status']):
   return await i.response.send_message('這個 Step 已開始，不能再調整順序。',ephemeral=True)
  if not can_edit_workflow_step(target['status']):
   return await i.response.send_message('不能插到已開始或已完成的 Step 前面。',ephemeral=True)

  ss=await self.steps(t['task_id'])
  editable=[x for x in ss if can_edit_workflow_step(x['status'])]
  ordered=[x for x in editable if x['step_id']!=fresh['step_id']]
  pos=next((idx for idx,x in enumerate(ordered) if x['step_id']==target['step_id']),None)
  if pos is None:return await i.response.send_message('目標位置目前不可使用。',ephemeral=True)
  ordered.insert(pos,fresh)
  orders=sorted(int(x['step_order']) for x in editable)

  current=await self.current(t)
  switch_current=bool(current and int(current.get('accepted_ts') or 0)==0 and current['status']=='pending')

  async with aiosqlite.connect(DB_PATH) as d:
   for x in editable:await d.execute('UPDATE club_task_steps SET step_order=? WHERE step_id=?',(-100000-int(x['step_id']),x['step_id']))
   for order,x in zip(orders,ordered):await d.execute('UPDATE club_task_steps SET step_order=?,updated_ts=? WHERE step_id=?',(order,now(),x['step_id']))
   new_current=ordered[0] if switch_current and ordered else None
   if new_current:await d.execute('UPDATE club_tasks SET current_step_id=? WHERE task_id=?',(new_current['step_id'],t['task_id']))
   await d.commit()

  nt=await self.task(t['thread_id']);await self.sync(nt)
  if new_current and int(new_current['step_id'])!=int(current['step_id']):
   await self.clear_dynamic(nt)
   ns=await self.step_by_id(new_current['step_id'])
   await self.announce_active_step(nt,ns,heading='🔀 **流程順序已調整，新的目前階段**')
   await i.response.send_message(f"✅ 已將 **{fresh['title']}** 插入指定位置；因原目前 Step 尚未確認收到，已切換目前 Step 並通知新的負責人。",ephemeral=True)
  else:
   await i.response.send_message(f"✅ 已將 **{fresh['title']}** 插入指定 Step 前。",ephemeral=True)

 async def set_immediate(self,i,t,s):
  if not i.response.is_done():await i.response.defer(ephemeral=True)
  try:
   fresh=await self.step_by_id(s['step_id'])
   if not fresh or not can_edit_workflow_step(fresh['status']):
    return await i.followup.send('此 Step 已開始或完成，不能修改啟動條件。',ephemeral=True)
   async with aiosqlite.connect(DB_PATH) as d:
    await d.execute("UPDATE club_task_steps SET activation_mode='immediate',dependencies_json='[]',status='waiting',card_message_id=0,updated_ts=? WHERE step_id=?",(now(),fresh['step_id']))
    await d.commit()
   nt=await self.task(t['thread_id'])
   await self.activate_step(nt,await self.step_by_id(fresh['step_id']),'▶️ **平行階段已啟動**')
   await self.sync(nt)
   await i.followup.send('✅ 已設為立即啟動。',ephemeral=True)
  except Exception as e:
   logging.exception('workflow immediate activation edit failed')
   await i.followup.send(f'❌ 啟動條件更新失敗：{type(e).__name__}: {e}',ephemeral=True)

 async def set_dependencies(self,i,t,s,ids):
  if not i.response.is_done():await i.response.defer(ephemeral=True)
  try:
   fresh=await self.step_by_id(s['step_id'])
   if not fresh or not can_edit_workflow_step(fresh['status']):
    return await i.followup.send('此 Step 已開始或完成，不能修改啟動條件。',ephemeral=True)
   if fresh['step_id'] in ids:return await i.followup.send('Step 不能依賴自己。',ephemeral=True)
   async with aiosqlite.connect(DB_PATH) as d:
    await d.execute("UPDATE club_task_steps SET activation_mode='dependencies',dependencies_json=?,status='waiting',card_message_id=0,updated_ts=? WHERE step_id=?",(json.dumps(ids),now(),fresh['step_id']))
    await d.commit()
   ss=await self.steps(t['task_id'])
   picked=[x for x in ss if int(x['step_id']) in ids]
   others=[x for x in ss if int(x['step_id']) not in ids and int(x['step_id'])!=int(fresh['step_id'])]
   chosen='、'.join(f"Step {x['step_order']}" for x in picked) or '未設定'
   excluded='、'.join(f"Step {x['step_order']}" for x in others)
   nt=await self.task(t['thread_id']);await self.activate_ready(nt);await self.sync(nt)
   msg=f"✅ **已更新前置條件**\n此 Step 會等待 **{chosen} 全部完成** 後自動啟動。"
   if excluded:msg+=f"\n其他未選取的 Step（{excluded}）**不影響此 Step 啟動**。"
   await i.followup.send(msg,ephemeral=True)
  except Exception as e:
   logging.exception('workflow dependency edit failed')
   await i.followup.send(f'❌ 前置條件更新失敗：{type(e).__name__}: {e}',ephemeral=True)

 async def start_add(self,i):
  t=await self.task(i.channel.id)
  if not t:return await i.response.send_message('這不是流程任務。',ephemeral=True)
  if i.user.id!=int(t['creator_id']) and not i.user.guild_permissions.manage_guild:return await i.response.send_message('只有建立任務者或管理員可以新增步驟。',ephemeral=True)
  o=await self.tc()._category_options();await i.response.send_message('選擇本步驟負責組別：',view=GV(self,t,o),ephemeral=True)
 async def add(self,t,title,desc,g,u,d,mode,bef,inter,activation='linear',deps=None,insert_before=None,unaccepted_seconds=0):
  ss=await self.steps(t['task_id']);order=len(ss)+1;n=now();first=(not ss or t.get('status')=='completed');prev=ss[-1] if ss else None
  deps=list(deps or [])
  if first:activation='immediate';deps=[]
  elif activation=='linear':activation='dependencies';deps=[int(prev['step_id'])] if prev else []
  status='waiting'
  async with aiosqlite.connect(DB_PATH) as db:
   c=await db.execute('INSERT INTO club_task_steps(task_id,step_order,title,description,group_name,assignee_id,deadline_ts,status,reminder_mode,reminder_before_json,reminder_interval_seconds,reminder_anchor_ts,created_ts,updated_ts,activation_mode,dependencies_json,card_message_id,unaccepted_reminder_seconds,unaccepted_reminder_sent) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,0)',(t['task_id'],order,title,desc,g,u,d,status,mode,json.dumps(bef),inter,n,n,n,activation,json.dumps(deps),int(unaccepted_seconds or 0)));sid=c.lastrowid
   if first:await db.execute("UPDATE club_tasks SET status='in_progress',completed_ts=0,archived_ts=0,current_step_id=0 WHERE task_id=?",(t['task_id'],))
   await db.commit()
  if insert_before:
   target=await self.step_by_id(int(insert_before));newstep=await self.step_by_id(int(sid))
   if target and can_edit_workflow_step(target['status']):
    allsteps=await self.steps(t['task_id']);editable=[x for x in allsteps if can_edit_workflow_step(x['status'])]
    ordered=[x for x in editable if int(x['step_id'])!=int(sid)];pos=next((j for j,x in enumerate(ordered) if int(x['step_id'])==int(target['step_id'])),None)
    if pos is not None:
     ordered.insert(pos,newstep);orders=sorted(int(x['step_order']) for x in editable)
     async with aiosqlite.connect(DB_PATH) as db:
      for x in editable:await db.execute('UPDATE club_task_steps SET step_order=? WHERE step_id=?',(-100000-int(x['step_id']),x['step_id']))
      for order,x in zip(orders,ordered):await db.execute('UPDATE club_task_steps SET step_order=? WHERE step_id=?',(order,x['step_id']))
      await db.commit()
  nt=await self.task(t['thread_id']);step=await self.step_by_id(sid)
  if first or activation=='immediate':await self.activate_step(nt,step,'▶️ **平行階段已啟動**' if not first else '▶️ **流程階段已啟動**')
  elif activation=='dependencies' and await self.deps_done(step):await self.activate_step(nt,step,'▶️ **前置工作已完成，階段已啟動**')
  await self.sync(nt);return await self.step_by_id(sid)
 async def accept_card(self,i):
  t=await self.task(i.channel.id);s=await self.step_by_card(i.message.id)
  if t and t.get('status') in ('cancelled','completed'):
   try:await i.message.edit(view=None)
   except Exception:pass
   return await i.response.send_message('這個流程任務已結束，所有操作已停用。',ephemeral=True)
  if not t or not s:return await i.response.send_message('找不到這張 Step 工作卡。',ephemeral=True)
  if i.user.id!=int(s['assignee_id']):return await i.response.send_message('只有本 Step 負責人可以確認。',ephemeral=True)
  if s['status']!='pending':return await i.response.send_message('此 Step 不需要再次確認。',ephemeral=True)
  accepted=now()
  async with aiosqlite.connect(DB_PATH) as d:
   await d.execute("UPDATE club_task_steps SET status='in_progress',accepted_ts=?,reminder_anchor_ts=?,reminder_last_sent_ts=0,updated_ts=? WHERE step_id=?",(accepted,accepted,accepted,s['step_id']))
   await d.execute('DELETE FROM workflow_reminder_events WHERE step_id=?',(s['step_id'],))
   await d.commit()
  self.wake_watcher()
  # 確認收到要留下公開歷程；原工作卡移除確認按鈕，只保留提交。
  await i.response.send_message(
   f"✅ **已確認收到本階段**\nStep {s['step_order']}｜**{s['title']}**\n負責人：{i.user.mention}",
   allowed_mentions=discord.AllowedMentions(users=True,roles=False,everyone=False)
  )
  try:await i.message.edit(view=WorkflowSubmitOnlyView(self))
  except Exception:logging.exception('workflow accept card button cleanup failed')
  await self.sync(await self.task(i.channel.id))
 async def submit_card(self,i):
  t=await self.task(i.channel.id);s=await self.step_by_card(i.message.id)
  if t and t.get('status') in ('cancelled','completed'):
   try:await i.message.edit(view=None)
   except Exception:pass
   return await i.response.send_message('這個流程任務已結束，所有操作已停用。',ephemeral=True)
  if not t or not s:return await i.response.send_message('找不到這張 Step 工作卡。',ephemeral=True)
  if i.user.id!=int(s['assignee_id']):return await i.response.send_message('只有本 Step 負責人可以提交。',ephemeral=True)
  # rejected 表示先前已確認並提交過；退回後不要求再次確認。
  if s['status']=='rejected' and not int(s.get('accepted_ts') or 0):
   # 相容早期舊資料：既然已能進到 rejected，就視為已確認收到並補 accepted_ts。
   async with aiosqlite.connect(DB_PATH) as d:
    await d.execute("UPDATE club_task_steps SET accepted_ts=?,reminder_anchor_ts=? WHERE step_id=?",(now(),now(),s['step_id']));await d.commit()
   s=await self.step_by_card(i.message.id) or s
  if not int(s.get('accepted_ts') or 0):return await i.response.send_message('請先確認收到此 Step。',ephemeral=True)
  if s['status'] not in ('in_progress','rejected'):return await i.response.send_message('此 Step 目前無法提交。',ephemeral=True)
  async with aiosqlite.connect(DB_PATH) as d:await d.execute("UPDATE club_task_steps SET status='pending_review',submitted_ts=?,updated_ts=? WHERE step_id=?",(now(),now(),s['step_id']));await d.commit()
  await i.response.send_message(f'📤 已提交，等待{review_description(policy_for(self.bot,workflow=True))}驗收。',ephemeral=True);await i.message.edit(view=None)
  card=await self.public(t,f"📤 **Step {s['step_order']} 已提交驗收**\n<@{t['creator_id']}>，<@{i.user.id}> 已提交 **{s['title']}**。",view=Review(self))
  if card:
   async with aiosqlite.connect(DB_PATH) as d:await d.execute('UPDATE club_task_steps SET card_message_id=? WHERE step_id=?',(card.id,s['step_id']));await d.commit()
  await self.sync(await self.task(i.channel.id))
 async def approve_card(self,i):
  t=await self.task(i.channel.id);s=await self.step_by_card(i.message.id)
  if t and t.get('status') in ('cancelled','completed'):
   try:await i.message.edit(view=None)
   except Exception:pass
   return await i.response.send_message('這個流程任務已結束，所有操作已停用。',ephemeral=True)
  if not t or not s:return await i.response.send_message('找不到這張 Step 驗收卡。',ephemeral=True)
  policy=policy_for(self.bot,workflow=True)
  if not can_review(policy,i.user,t['creator_id']):return await i.response.send_message(f'依目前驗收規則，只有{review_description(policy)}可以驗收。',ephemeral=True)
  if s['status']!='pending_review':return await i.response.send_message('此 Step 尚未提交驗收。',ephemeral=True)
  async with aiosqlite.connect(DB_PATH) as d:await d.execute("UPDATE club_task_steps SET status='completed',completed_ts=?,reviewed_by=?,updated_ts=? WHERE step_id=?",(now(),i.user.id,now(),s['step_id']));await d.commit()
  await i.response.send_message('✅ 此 Step 已驗收。',ephemeral=True);await i.message.edit(view=None)
  await self.public(t,f"✅ **Step {s['step_order']} 驗收完成**｜**{s['title']}**｜完成者 <@{s['assignee_id']}>｜驗收者 <@{i.user.id}>")
  nt=await self.task(i.channel.id);await self.activate_ready(nt);ss=await self.steps(nt['task_id'])
  if ss and all(x['status']=='completed' for x in ss):
   async with aiosqlite.connect(DB_PATH) as d:await d.execute("UPDATE club_tasks SET status='completed',completed_ts=? WHERE task_id=?",(now(),nt['task_id']));await d.commit()
   nt=await self.task(i.channel.id);await self.sync_outer_status_tag(nt,'completed');await self.public(nt,f"🏁 **流程任務全部完成**\n**{nt['title']}** 已完成所有步驟。\n本貼文將於 {ARCHIVE_HOURS} 小時後自動封存。")
  await self.sync(await self.task(i.channel.id))
 async def reject_card(self,i,tid,mid,reason):
  t=await self.task(tid);s=await self.step_by_card(mid)
  if t and t.get('status') in ('cancelled','completed'):
   return await i.response.send_message('這個流程任務已結束，所有操作已停用。',ephemeral=True)
  if not t or not s:return await i.response.send_message('找不到這張 Step 驗收卡。',ephemeral=True)
  policy=policy_for(self.bot,workflow=True)
  if not can_review(policy,i.user,t['creator_id']):return await i.response.send_message(f'依目前驗收規則，只有{review_description(policy)}可以退回。',ephemeral=True)
  if s['status']!='pending_review':return await i.response.send_message('此 Step 尚未提交驗收。',ephemeral=True)
  async with aiosqlite.connect(DB_PATH) as d:await d.execute("UPDATE club_task_steps SET status='rejected',review_note=?,reviewed_by=?,updated_ts=? WHERE step_id=?",(reason,i.user.id,now(),s['step_id']));await d.commit()
  await i.response.send_message('↩️ 已退回此 Step。',ephemeral=True)
  try:await i.message.edit(view=None)
  except:pass
  # 退回後 accepted_ts 保留，代表不需要重新確認收到。
  # 新卡只保留「提交本階段」，且使用已註冊的 persistent view，重啟後仍可提交。
  card=await self.public(t,f"↩️ **Step {s['step_order']} 退回修改**\n負責人：<@{s['assignee_id']}>\n**{s['title']}**\n原因：{reason}\n修改後可直接再次提交。",view=WorkflowSubmitOnlyView(self))
  if card:
   async with aiosqlite.connect(DB_PATH) as d:await d.execute('UPDATE club_task_steps SET card_message_id=? WHERE step_id=?',(card.id,s['step_id']));await d.commit()
  await self.dm(t,s,f"↩️ 流程 Step 被退回｜**{t['title']}**\nStep {s['step_order']}：{s['title']}\n原因：{reason}");await self.sync(await self.task(tid))
 @tasks.loop(hours=6)
 async def watcher(self):
  n=now()
  async with aiosqlite.connect(DB_PATH) as d:
   d.row_factory=aiosqlite.Row;c=await d.execute("SELECT s.*,t.thread_id,t.title task_title FROM club_task_steps s JOIN club_tasks t ON t.task_id=s.task_id WHERE t.task_type='workflow' AND t.status NOT IN ('cancelled','completed') AND s.card_message_id>0 AND s.status IN ('pending','in_progress','rejected')");rows=[dict(r) for r in await c.fetchall()]
   c=await d.execute("SELECT * FROM club_tasks WHERE task_type='workflow' AND status='completed' AND completed_ts>0 AND archived_ts=0 AND completed_ts<=?",(n-ARCHIVE_HOURS*3600,));done=[dict(r) for r in await c.fetchall()]
  for s in rows:
   # Step 啟動後指定時間仍未確認：只重送一次與初次相同的 DM。
   ua=int(s.get('unaccepted_reminder_seconds') or 0);sent=int(s.get('unaccepted_reminder_sent') or 0)
   if s.get('status')=='pending' and int(s.get('accepted_ts') or 0)==0 and ua>0 and not sent and n>=int(s.get('reminder_anchor_ts') or s.get('created_ts') or n)+ua:
    try:
     t=await self.task(int(s['thread_id']))
     if await self.send_initial_step_dm(t,s):
      async with aiosqlite.connect(DB_PATH) as d:await d.execute('UPDATE club_task_steps SET unaccepted_reminder_sent=1 WHERE step_id=?',(s['step_id'],));await d.commit()
    except Exception:logging.exception('workflow unaccepted reminder failed')
   # Step 逾期時：首次在任務貼文留下公開記錄，並每天私訊提醒一次。
   if int(s.get('deadline_ts') or 0)>0 and n>=int(s['deadline_ts']):
    day=max(1,((n-int(s['deadline_ts']))//86400)+1);okey=f"overdue:{day}"
    async with aiosqlite.connect(DB_PATH) as d:
     c=await d.execute('SELECT 1 FROM workflow_reminder_events WHERE step_id=? AND reminder_key=?',(s['step_id'],okey));exists=await c.fetchone()
     c=await d.execute("SELECT 1 FROM workflow_reminder_events WHERE step_id=? AND reminder_key='overdue:public'",(s['step_id'],));public_exists=await c.fetchone()
    try:
     t=await self.task(int(s['thread_id']))
     if not public_exists:
      public_msg=format_overdue_notice(
       task_title=s['task_title'],step_order=s['step_order'],step_title=s['title'],
       assignee_id=s['assignee_id'],deadline_text=fmt(s['deadline_ts'])
      )
      public_card=await self.public(t,public_msg)
      if public_card:
       async with aiosqlite.connect(DB_PATH) as d:
        await d.execute("INSERT OR IGNORE INTO workflow_reminder_events(step_id,reminder_key,sent_ts) VALUES(?,?,?)",(s['step_id'],'overdue:public',n));await d.commit()
     if not exists:
      if await self.dm(t,s,f"⚠️ 流程步驟已逾期｜**{s['task_title']}**\nStep {s['step_order']}：**{s['title']}**\n原期限：{fmt(s['deadline_ts'])}\n目前仍未完成，請儘速處理。"):
       async with aiosqlite.connect(DB_PATH) as d:
        await d.execute('INSERT OR IGNORE INTO workflow_reminder_events(step_id,reminder_key,sent_ts) VALUES(?,?,?)',(s['step_id'],okey,n));await d.commit()
    except Exception:logging.exception('workflow overdue reminder failed')
   due=False;key=''
   due,key=recurring_reminder_due(s,n)
   if not due and s['reminder_mode']=='deadline' and int(s['deadline_ts'] or 0)>0:
    try:vals=json.loads(s['reminder_before_json'] or '[86400]')
    except:vals=[86400]
    for sec in vals:
     target=int(s['deadline_ts'])-int(sec)
     if target>=int(s.get('reminder_anchor_ts') or 0) and n>=target and n<int(s['deadline_ts']):key=f"d:{int(sec)}";due=True;break
   if not due:continue
   t=await self.task(int(s['thread_id']))
   if not t:continue
   async with aiosqlite.connect(DB_PATH) as d:
    c=await d.execute('SELECT 1 FROM workflow_reminder_events WHERE step_id=? AND reminder_key=?',(s['step_id'],key));exists=await c.fetchone()
    if exists:continue
   try:
    sent=await self.dm(t,s,format_reminder_notice(
      task_title=s['task_title'],step_title=s['title'],
      deadline_text=fmt(s['deadline_ts'])
     ))
    if not sent:continue
   except Exception:continue
   async with aiosqlite.connect(DB_PATH) as d:await d.execute('INSERT OR IGNORE INTO workflow_reminder_events(step_id,reminder_key,sent_ts) VALUES(?,?,?)',(s['step_id'],key,n));await d.execute('UPDATE club_task_steps SET reminder_last_sent_ts=? WHERE step_id=?',(n,s['step_id']));await d.commit()
  for t in done:
   try:
    await self.sync_outer_status_tag(t,'completed')
    await self.clear_all_views(t)
    th=await self.tc()._task_thread(t);await th.edit(archived=True,locked=False)
    async with aiosqlite.connect(DB_PATH) as d:await d.execute('UPDATE club_tasks SET archived_ts=? WHERE task_id=?',(n,t['task_id']));await d.commit()
   except Exception:logging.exception('workflow archive failed')
 @watcher.before_loop
 async def before(self):await self.bot.wait_until_ready()
async def setup(bot):await bot.add_cog(TaskWorkflow(bot))
