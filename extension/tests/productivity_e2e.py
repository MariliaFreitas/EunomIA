"""Teste ponta a ponta das funcionalidades de produtividade no painel (entrega complementar).

Usa a estrutura de quality_e2e.py: API real com SQLite temporário, painel gerado em `extension/dist` num Chrome
headless, Google e Gemini simulados. O reconhecimento de voz do Chrome é substituído por um simulador no navegador:
o teste verifica o que o painel faz com o texto e com os erros, não a qualidade do reconhecimento.

Uso (na raiz, depois de `npm run build` em extension):
    backend/.venv/bin/python extension/tests/productivity_e2e.py
"""

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import quality_e2e as harness  # noqa: E402

from app.db import connect, initialize_database  # noqa: E402
from app.features import productivity  # noqa: E402
from app.google_integration import SCOPES  # noqa: E402

TZ = harness.TZ
NOW = datetime.now(TZ)
MEETING = "abababab-abab-4bab-8bab-abababababab"
TASK = "cdcdcdcd-cdcd-4dcd-8dcd-cdcdcdcdcdcd"
OWNER = "a@ex.com"


def seed():
    initialize_database()
    with connect() as db:
        for table in ("email_events", "emails", "tasks", "events", "decision_history", "event_calendar_links",
                      "integrations", "delegations", "reminders"):
            db.execute(f"DELETE FROM {table}")
        credentials = json.dumps({"token": "t", "refresh_token": "r", "client_id": "c", "client_secret": "s", "scopes": SCOPES})
        db.execute("INSERT INTO integrations(name,credentials_json,account_email,account_name,connection_id) VALUES (?,?,?,?,?)",
                   (f"google:{OWNER}", credentials, OWNER, "Conta A", "conn-a"))
        start = (NOW + timedelta(days=2)).replace(hour=14, minute=0, second=0, microsecond=0)
        db.execute("""INSERT INTO events(id,user_id,title,description,starts_at,ends_at,status,source,updated_at,attendees_json)
                      VALUES (?,'demo','Apresentação Atlas','Apresentar a proposta',?,?,'pending','manual','x',?)""",
                   (MEETING, start.isoformat(), (start + timedelta(hours=1)).isoformat(), json.dumps(["bruno@cliente.test"])))
        db.execute("""INSERT INTO tasks(id,user_id,title,due_at,status,source) VALUES (?,'demo','Revisar orçamento',?,'pending','manual')""",
                   (TASK, (NOW + timedelta(days=3)).isoformat()))
        messages = [{"id": "m1", "sender": f"Ana <{OWNER}>", "received_at": (NOW - timedelta(days=5)).isoformat()}]
        productivity.store_delegations(db, "t1", messages, [{
            "title": "Enviar os indicadores", "assignee_name": "Bruno", "assignee_email": "bruno@cliente.test",
            "requested_message_id": "m1", "due_date": (NOW - timedelta(days=1)).date().isoformat(), "status": "open"}], OWNER)
        reminder_id = "efefefef-efef-4fef-8fef-efefefefefef"
        db.execute("""INSERT INTO reminders(id,user_id,title,rule,at_time,next_at,active,created_at)
                      VALUES (?,'demo','Pagar o boleto','weekly','09:00',?,1,?)""",
                   (reminder_id, (NOW - timedelta(minutes=5)).isoformat(), NOW.isoformat()))


def fake_interpret(message, context):
    text = message.casefold()
    if "aguardando" in text:
        return harness.parsed("query_followups")
    if "valor" in text:
        return harness.parsed("search_emails", query="último valor da Atlas")
    if "lembre" in text:
        return harness.parsed("create_reminder", title="Ligar para o contador", time="10:00")
    if "o que tenho" in text:
        day = (NOW + timedelta(days=2)).date().isoformat()
        return harness.parsed("query_agenda", range_start=day, range_end=day)
    return harness.parsed("smalltalk")


SEARCH = {"found": True, "answer": "O último valor foi R$ 45.500.", "uncertainty": "", "queries": ["Atlas"],
          "sources": [{"id": "a2", "subject": "Re: Proposta Atlas", "sender": "Carlos <carlos@atlas.test>",
                       "received_at": (NOW - timedelta(days=2)).isoformat(), "account": OWNER,
                       "gmail_url": "https://mail.google.com/mail/?authuser=a%40ex.com#all/th-a2"}]}

SHIM = harness.SCRIPT[:harness.SCRIPT.index("window.addEventListener('load'")]
CHECKS = r"""
const localStore={};
window.chrome.storage.local={get:async(k)=>({[k]:localStore[k]}),set:async(v)=>{Object.assign(localStore,v)},remove:async(k)=>{delete localStore[k]},
  onChanged:{addListener:()=>{},removeListener:()=>{}}};
window.chrome.tabs={create:async(o)=>{window.__tabs=(window.__tabs||[]).concat(o.url)}};
window.chrome.runtime={getURL:(p)=>'chrome-extension://teste/'+p};
window.__voice={mode:'ok'};
window.__realRecognition=typeof window.SpeechRecognition==='function'||typeof window.webkitSpeechRecognition==='function';
window.SpeechRecognition=window.webkitSpeechRecognition=class{constructor(){this.lang='';}start(){
  setTimeout(()=>{
    if(window.__voice.mode==='denied'){this.onerror&&this.onerror({error:'not-allowed'});this.onend&&this.onend();return;}
    this.onresult&&this.onresult({resultIndex:0,results:[{isFinal:false,0:{transcript:'marque uma reunião'}}]});
    setTimeout(()=>{this.onresult&&this.onresult({resultIndex:0,results:[{isFinal:true,0:{transcript:'marque uma reunião amanhã às 10h'}}]});
      this.onend&&this.onend();window.__voice.lang=this.lang;},60);
  },60);}stop(){this.onend&&this.onend()}abort(){}};
window.addEventListener('load',async()=>{
 const pause=(ms=100)=>new Promise(r=>setTimeout(r,ms));
 const check=(v,m)=>{if(!v)throw new Error(m)};
 const wait=async(f,m='UI wait timed out')=>{for(let i=0;i<150;i++){try{if(f())return f()}catch{} await pause()}throw new Error(m)};
 const has=t=>document.body.textContent.includes(t);
 const button=(t,root=document)=>{const all=[...root.querySelectorAll('button')];return all.find(b=>b.textContent.trim().startsWith(t))||all.find(b=>b.textContent.includes(t))};
 const tab=t=>[...document.querySelectorAll('[role="tab"]')].find(b=>b.textContent.includes(t));
 const stats=()=>fetch('/stats').then(r=>r.json());
 const shot=async(name)=>{await pause(450);window.__shot=name;await wait(()=>window.__shot===null,'screenshot timeout '+name)};
 const setValue=(el,v)=>{Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set.call(el,v);el.dispatchEvent(new Event('input',{bubbles:true}))};
 const say=async(text,expect)=>{setValue(document.querySelector('#composer'),text);await pause(50);
   document.querySelector('[aria-label="Enviar mensagem"]').click();await wait(()=>has(expect),'Resposta não chegou: '+expect)};
 const noOverflow=()=>document.documentElement.scrollWidth<=window.innerWidth+1;
 const steps=[];
 const done=(text)=>{const r=document.createElement('pre');r.id='ui-check';r.textContent=text;document.body.append(r)};
 try{
  await wait(()=>has('a@ex.com'),'Painel não carregou');

  // Lembrete vencido na visão geral; concluir agenda a próxima ocorrência.
  await wait(()=>has('Lembrete agora')&&has('Pagar o boleto'),'Lembrete vencido não apareceu');
  check(has('Aguardando terceiros')&&has('Enviar os indicadores')&&has('prazo vencido'),'Pedido a terceiros ausente');
  check(noOverflow(),'Visão geral com rolagem horizontal');
  await shot('prod-visao-geral');
  document.querySelector('[aria-label="Concluir Pagar o boleto"]').click();
  await wait(()=>has('Feito. Próximo:'),'Conclusão do lembrete não informada');
  steps.push('Lembrete recorrente concluído e reagendado');

  // Adiar pelos detalhes; o item sai das aprovações e pode voltar.
  tab('Aprovações').click();
  await wait(()=>button('Revisar orçamento'),'Tarefa pendente ausente');
  button('Revisar orçamento').click();
  await wait(()=>document.querySelector('#detail-title'));
  const sheet=document.querySelector('#detail-title').closest('section');
  button('Adiar sem mudar o prazo',sheet).click();
  await wait(()=>document.querySelector('[role="menu"]'),'Opções de adiamento ausentes');
  check(has('O prazo e o horário não mudam'),'Aviso de prazo preservado ausente');
  await shot('prod-adiar');
  [...document.querySelectorAll('[role="menuitem"]')].find(b=>b.textContent.includes('Amanhã às 9h')).click();
  await wait(()=>has('Adiado até'),'Adiamento não confirmado');
  button('Voltar',sheet)?.click(); await pause(300);
  await wait(()=>has('1 item adiado'),'Item adiado não listado');
  check(![...document.querySelectorAll('article')].some(a=>a.textContent.includes('Revisar orçamento')),'Item adiado continua nas pendências');
  document.querySelector('details summary').click(); await pause(100);
  button('Trazer de volta').click();
  await wait(()=>!has('1 item adiado'),'Item não voltou');
  steps.push('Adiar sem mudar o prazo e trazer de volta');

  // Preparação da reunião nos detalhes.
  await wait(()=>button('Apresentação Atlas'));
  button('Apresentação Atlas').click();
  await wait(()=>document.querySelector('#detail-title')?.textContent.includes('Apresentação Atlas'));
  const meeting=document.querySelector('#detail-title').closest('section');
  button('Preparação da reunião',meeting).click();
  await wait(()=>meeting.textContent.includes('Pendências com os participantes')&&meeting.textContent.includes('Enviar os indicadores'),'Pendência do participante ausente no preparo');
  const input=meeting.querySelector('input[placeholder^="Ex.: revisar"]');
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,'Revisar a proposta');input.dispatchEvent(new Event('input',{bubbles:true}));
  await pause(50); button('Adicionar',meeting).click();
  await wait(()=>meeting.textContent.includes('Revisar a proposta'),'Preparação não apareceu');
  button('Resumo para chegar preparado',meeting).click();
  await wait(()=>meeting.textContent.includes('Levar a proposta impressa'),'Resumo da reunião ausente');
  await shot('prod-preparacao-reuniao');
  button('Voltar',meeting)?.click(); await pause(300);
  steps.push('Preparação da reunião com tarefa, pendências e resumo');

  // Conversa: pedidos a terceiros, cobrança, fontes, fila e voz.
  tab('Conversa').click();
  await say('o que estou aguardando?','pedido aguardando terceiros');
  button('Cobrança').click();
  await wait(()=>document.querySelector('[aria-labelledby="followup-title"] textarea'),'Rascunho não abriu pela conversa');
  document.querySelector('[aria-labelledby="followup-title"] [aria-label="Fechar"]').click(); await pause(400);
  await say('qual foi o último valor da Atlas?','R$ 45.500');
  const link=[...document.querySelectorAll('[aria-label="Fontes"] a')].find(a=>a.textContent.includes('Re: Proposta Atlas'));
  check(link&&link.href.startsWith('https://mail.google.com/'),'Fonte sem link');
  await say('1. me lembre de ligar para o contador às 10h\n2. o que tenho na quarta?','Lembrete criado');
  const chip=button('Tratar agora: o que tenho na quarta?');
  check(chip,'Pedido seguinte sem atalho');
  await shot('prod-fila-de-pedidos');
  chip.click();
  await wait(()=>has('Apresentação Atlas')&&!button('Tratar agora: o que tenho na quarta?'),'Pedido da fila não foi tratado');
  steps.push('Pedidos a terceiros, cobrança, fontes e fila de pedidos na conversa');

  const before=document.querySelectorAll('#panel-view p').length;
  document.querySelector('[aria-label="Ditar mensagem"]').click();
  await wait(()=>document.querySelector('#composer').value==='marque uma reunião amanhã às 10h','Texto ditado não chegou ao campo');
  check(window.__voice.lang==='pt-BR','Reconhecimento fora do português');
  await pause(200);
  check(document.querySelectorAll('#panel-view p').length===before,'Texto ditado foi enviado sem confirmação');
  window.__voice.mode='denied';
  setValue(document.querySelector('#composer'),'');
  document.querySelector('[aria-label="Ditar mensagem"]').click();
  await wait(()=>has('bloqueou o microfone'),'Bloqueio do microfone não informado');
  await shot('prod-voz-permissao');
  button('Permitir microfone').click();
  check((window.__tabs||[])[0]?.endsWith('src/permission/index.html'),'Página de permissão não aberta');
  steps.push('Ditado em português no campo, sem envio automático; bloqueio orientado'+(window.__realRecognition?' (API de voz presente no Chrome)':''));

  // Varredura só do que é novo e varredura automática.
  document.querySelector('[aria-label="Varrer e-mails"]').click();
  await wait(()=>button('Varrer só o que chegou'),'Opção incremental ausente');
  const auto=[...document.querySelectorAll('label')].find(l=>l.textContent.includes('Varrer automaticamente'));
  auto.querySelector('input').click(); await pause(100);
  check(localStore['eunomia.autoScan']?.enabled===true,'Preferência de varredura automática não salva');
  button('Varrer só o que chegou').click();
  await wait(()=>has('Varredura concluída'),'Varredura incremental não concluiu');
  const sync=(await stats()).sync.at(-1);
  check(sync&&sync.incremental===true,'Backend não recebeu varredura incremental: '+JSON.stringify(sync));
  steps.push('Varredura incremental e preferência de varredura automática');

  done('PASS: '+steps.join(' | '));
 }catch(error){done('FAIL: '+error.message+' | concluídos: '+steps.join(' | '))}
});
"""


def fake_sync(since=None, until=None, account_email=None, *, since_at=None, incremental=False):
    harness.log["sync"].append({"incremental": incremental})
    return {"emails": 2, "threads": 1, "email_threads_with_events": 0, "pending_items": 0, "skipped": {},
            "accounts_scanned": 1, "account_errors": [], "account_ranges": [{"account_email": OWNER, "since": NOW.isoformat()}]}


harness.SCRIPT = SHIM + CHECKS
harness.seed = seed
harness.fake_interpret = fake_interpret
harness.fake_sync = fake_sync

if __name__ == "__main__":
    with patch("app.features.productivity.search_emails", return_value=SEARCH), \
            patch("app.productivity_api.gmail_services", return_value=[]), \
            patch("app.productivity_api.busy_in_google", return_value=[]), \
            patch("app.features.productivity.generate_natural_response",
                  side_effect=lambda prompt: "- Levar a proposta impressa" if "reunião" in prompt else "Olá, Bruno! Texto."):
        harness.main()
