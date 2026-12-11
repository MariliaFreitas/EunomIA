"""Teste ponta a ponta da escolha da conta Google de uma tarefa no painel.

Usa a mesma estrutura de quality_e2e.py: API real com SQLite temporário, painel gerado em `extension/dist`
num Chrome headless e Google simulado. Verifica que um prazo vindo de uma conta sem permissão do Google Tasks
não é criado em outra conta sem confirmação explícita, e que uma tarefa sem origem pede a conta quando há mais
de uma possível.

Uso (na raiz, depois de `npm run build` em extension):
    backend/.venv/bin/python extension/tests/tasks_account_e2e.py
"""

import json
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import quality_e2e as harness  # noqa: E402

from app.db import connect, initialize_database  # noqa: E402
from app.google_integration import SCOPES  # noqa: E402

TASKS_SCOPE = "https://www.googleapis.com/auth/tasks"
EMAIL_TASK = "77777777-7777-4777-8777-777777777777"
MANUAL_TASK = "88888888-8888-4888-8888-888888888888"


def seed():
    initialize_database()
    with connect() as db:
        for table in ("email_events", "emails", "tasks", "events", "decision_history", "event_calendar_links", "integrations"):
            db.execute(f"DELETE FROM {table}")
        for email, scopes in (("a@ex.com", SCOPES), ("b@ex.com", [s for s in SCOPES if s != TASKS_SCOPE]), ("c@ex.com", SCOPES)):
            credentials = json.dumps({"token": "t", "refresh_token": "r", "client_id": "c", "client_secret": "s", "scopes": scopes})
            db.execute("INSERT INTO integrations(name,credentials_json,account_email,account_name,connection_id) VALUES (?,?,?,?,?)",
                       (f"google:{email}", credentials, email, email, "conn-" + email))
        due = harness.at(harness.DAY_A, 18)
        db.execute("""INSERT INTO tasks(id,user_id,title,description,status,source,inbox_email,due_at)
                      VALUES (?,'demo','Enviar indicadores trimestrais','','pending','email','b@ex.com',?)""", (EMAIL_TASK, due))
        db.execute("""INSERT INTO tasks(id,user_id,title,description,status,source,due_at)
                      VALUES (?,'demo','Renovar seguro do carro','','pending','manual',?)""", (MANUAL_TASK, due))


def fake_create_task(**kwargs):
    harness.log["created"].append({"title": kwargs["title"], "account": kwargs.get("account_email")})
    return f"gt-{len(harness.log['created'])}"


SHIM = harness.SCRIPT[:harness.SCRIPT.index("window.addEventListener('load'")]
CHECKS = r"""
window.__opened=[];
window.open=(url)=>{window.__opened.push(String(url));return null};
window.addEventListener('load',async()=>{
 const pause=(ms=100)=>new Promise(r=>setTimeout(r,ms));
 const check=(v,m)=>{if(!v)throw new Error(m)};
 const wait=async(f,m='UI wait timed out')=>{for(let i=0;i<150;i++){try{if(f())return f()}catch{} await pause()}throw new Error(m)};
 const has=t=>document.body.textContent.includes(t);
 const button=(t,root=document)=>{const all=[...root.querySelectorAll('button')];return all.find(b=>b.textContent.trim().startsWith(t))||all.find(b=>b.textContent.includes(t))};
 const tab=t=>[...document.querySelectorAll('[role="tab"]')].find(b=>b.textContent.includes(t));
 const stats=()=>fetch('/stats').then(r=>r.json());
 const shot=async(name)=>{await pause(450);window.__shot=name;await wait(()=>window.__shot===null,'screenshot timeout '+name)};
 const dialog=()=>document.querySelector('[aria-labelledby="task-account-title"]');
 const steps=[];
 const done=(text)=>{const r=document.createElement('pre');r.id='ui-check';r.textContent=text;document.body.append(r)};
 const openTask=async(title)=>{
   tab('Aprovações').click();
   await wait(()=>button(title),'Tarefa não apareceu: '+title);
   button(title).click();
   await wait(()=>document.querySelector('#detail-title')?.textContent.includes(title),'Detalhes não abriram: '+title);
   button('Adicionar ao Google Tasks',document.querySelector('#detail-title').closest('section')).click();
   await wait(dialog,'Diálogo de conta não abriu para '+title);
 };
 try{
  await wait(()=>has('a@ex.com'),'Painel não carregou');

  // Prazo da conta b (sem permissão do Tasks): nada é criado sem decisão.
  await openTask('Enviar indicadores trimestrais');
  check(dialog().textContent.includes('Origem')&&dialog().textContent.includes('b@ex.com'),'Conta de origem não exibida');
  check(dialog().textContent.includes('não autorizou o Google Tasks'),'Ausência de permissão não informada');
  check((await stats()).created.length===0,'Tarefa criada antes da decisão');
  await shot('tarefa-conta-sem-permissao');
  steps.push('Origem sem permissão: nada criado e motivo exibido');

  button('Reconectar b@ex.com',dialog()).click();
  await wait(()=>window.__opened.length,'Reconectar não abriu a autorização');
  check(window.__opened[0].includes('account=b%40ex.com'),'Reconexão não sugere a conta de origem: '+window.__opened[0]);
  steps.push('Reconectar abre a autorização com a conta de origem sugerida');

  const select=dialog().querySelector('select');
  check([...select.options].map(o=>o.value).join(',')==='a@ex.com,c@ex.com','Opções inesperadas: '+[...select.options].map(o=>o.value));
  const setSelect=(el,v)=>{Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype,'value').set.call(el,v);el.dispatchEvent(new Event('change',{bubbles:true}))};
  setSelect(select,'c@ex.com'); await pause(80);
  check(dialog().textContent.includes('Destino')&&dialog().textContent.includes('c@ex.com'),'Conta de destino não exibida');
  check(button('Criar em c@ex.com',dialog()).disabled,'Criação em outra conta liberada sem confirmação');
  dialog().querySelector('input[type="checkbox"]').click(); await pause(80);
  check(!button('Criar em c@ex.com',dialog()).disabled,'Confirmação não libera a criação');
  await shot('tarefa-outra-conta-confirmada');
  button('Criar em c@ex.com',dialog()).click();
  await wait(()=>has('Google Tasks de c@ex.com (origem: b@ex.com)'),'Resultado não informa destino e origem');
  const created=(await stats()).created;
  check(created.length===1&&created[0].account==='c@ex.com','Tarefa não criada na conta escolhida: '+JSON.stringify(created));
  steps.push('Outra conta só com confirmação; destino e origem no aviso');

  // Tarefa sem origem com duas contas possíveis: pede a escolha.
  await wait(()=>!dialog());
  document.querySelector('[aria-label="Voltar"]')?.click();
  await openTask('Renovar seguro do carro');
  check(dialog().textContent.includes('Escolha a conta da tarefa'),'Tarefa manual não pediu a conta');
  check(!dialog().textContent.includes('Origem'),'Tarefa manual exibiu origem inexistente');
  const remember=[...dialog().querySelectorAll('label')].find(l=>l.textContent.includes('próximas tarefas'));
  check(remember,'Opção de preferência ausente');
  remember.querySelector('input').click(); await pause(60);
  await shot('tarefa-manual-escolha-de-conta');
  button('Criar em a@ex.com',dialog()).click();
  await wait(()=>has('Google Tasks de a@ex.com'),'Tarefa manual não confirmada');
  const settings=await fetch('/proxy/api/settings').then(r=>r.json());
  check(settings.tasks_default_account==='a@ex.com','Preferência não salva: '+JSON.stringify(settings));
  steps.push('Tarefa sem origem pede a conta e salva a preferência');

  done('PASS: '+steps.join(' | '));
 }catch(error){done('FAIL: '+error.message+' | concluídos: '+steps.join(' | '))}
});
"""

harness.SCRIPT = SHIM + CHECKS
harness.seed = seed

if __name__ == "__main__":
    with patch("app.main.create_google_task", side_effect=fake_create_task):
        harness.main()
