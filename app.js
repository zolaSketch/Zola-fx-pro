(() => {
  const $ = id => document.getElementById(id);
  const defaults = {agentrouter:'gpt-5', openai:'gpt-4o-mini', anthropic:'claude-sonnet-4-5', gemini:'gemini-2.5-flash', openrouter:'openai/gpt-4o-mini'};
  const names = {agentrouter:'AgentRouter', openai:'OpenAI', anthropic:'Anthropic', gemini:'Google Gemini', openrouter:'OpenRouter'};
  const load = (key, fallback) => { try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; } };
  let config = {...{provider:'openai',model:defaults.openai,systemPrompt:'',connectionMode:'direct'}, ...load('nura-settings', {})};
  if (!defaults[config.provider]) config.provider = 'openai';
  let chats = load('nura-chats', []); if (!Array.isArray(chats)) chats = [];
  let currentId = null, busy = false, busyChatId = null, toastTimer;
  const keyFor = provider => { try { return sessionStorage.getItem('nura-key-'+provider) || ''; } catch { return ''; } };
  const storeKey = (provider, value) => { try { if(value) sessionStorage.setItem('nura-key-'+provider, value); else sessionStorage.removeItem('nura-key-'+provider); return true; } catch { toast('Your browser could not store the key for this session.'); return false; } };
  function persist() { try { localStorage.setItem('nura-chats', JSON.stringify(chats)); localStorage.setItem('nura-settings', JSON.stringify(config)); } catch { toast('Could not save locally. Check your browser storage.'); } }
  function toast(text) { $('toast').textContent = text; $('toast').classList.remove('hidden'); clearTimeout(toastTimer); toastTimer = setTimeout(() => $('toast').classList.add('hidden'), 4500); }
  function updateStatus() { const connected = !!keyFor(config.provider); $('statusDot').classList.toggle('connected',connected); $('statusText').textContent = connected ? names[config.provider]+' key ready' : 'API not connected'; $('connectBtn').querySelector('span').textContent = connected ? 'API settings' : 'Connect API'; $('modelLabel').textContent = connected ? config.model : 'Choose a model'; }
  function currentChat() { return chats.find(c => c.id === currentId); }
  function renderHistory() {
    const list = $('historyList'), query = $('searchInput').value.trim().toLowerCase(); list.replaceChildren();
    const filtered = chats.filter(c => (c.title || '').toLowerCase().includes(query) || c.messages.some(m => m.content.toLowerCase().includes(query)));
    if (!filtered.length) { const p=document.createElement('div'); p.className='history-empty'; p.textContent=query ? 'No conversations found.' : 'Your conversations will show up here.'; list.append(p); return; }
    filtered.forEach(chat => { const row=document.createElement('div'); row.className='history-item'+(chat.id===currentId?' selected':''); const open=document.createElement('button'); open.className='history-open'; open.textContent=chat.title; open.title=chat.title; open.onclick=()=>{currentId=chat.id;render();closeSidebar();}; const del=document.createElement('button'); del.className='icon-button history-delete'; del.setAttribute('aria-label','Delete '+chat.title); del.innerHTML='<svg><use href="#i-trash"/></svg>'; del.onclick=()=>{if(confirm('Delete this conversation?')){chats=chats.filter(c=>c.id!==chat.id);if(currentId===chat.id)currentId=null;persist();render();}}; row.append(open,del);list.append(row); });
  }
  const escapeHtml = s => s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;');
  function markdown(text) {
    // Escape untrusted provider output before applying a small, safe Markdown subset.
    const blocks=[]; let html=escapeHtml(text).replace(/```[^\n]*\n?([\s\S]*?)```/g, (_,code)=>{blocks.push('<pre><code>'+code+'</code></pre>');return '\u0000'+(blocks.length-1)+'\u0000';});
    html=html.replace(/`([^`\n]+)`/g,'<code>$1</code>').replace(/\*\*([^*\n]+)\*\*/g,'<strong>$1</strong>').replace(/(^|\n)###? ([^\n]+)/g,'$1<strong>$2</strong>');
    html=html.split(/\n{2,}/).map(p=>'<p>'+p.replace(/\n/g,'<br>')+'</p>').join('');
    return html.replace(/\u0000(\d+)\u0000/g,(_,i)=>blocks[Number(i)]);
  }
  function render() {
    renderHistory(); const chat=currentChat(); $('welcome').classList.toggle('hidden',!!chat); $('conversation').classList.toggle('hidden',!chat); $('conversation').replaceChildren();
    if (!chat) return;
    chat.messages.forEach(msg=>{const item=document.createElement('article');item.className='message '+msg.role; const avatar=document.createElement('div');avatar.className='message-avatar';avatar.textContent=msg.role==='user'?'Y':'✳'; const body=document.createElement('div');body.className='message-body'; const heading=document.createElement('div');heading.className='message-heading';heading.textContent=msg.role==='user'?'You':'Nura'; if(msg.role==='assistant'&&msg.model){const tag=document.createElement('span');tag.textContent=msg.model;heading.append(tag);} const content=document.createElement('div');content.className='message-content';if(msg.role==='assistant')content.innerHTML=markdown(msg.content);else content.textContent=msg.content;body.append(heading,content);if(msg.role==='assistant'){const copy=document.createElement('button');copy.className='copy-message';copy.innerHTML='<svg><use href="#i-copy"/></svg> Copy';copy.onclick=async()=>{try{await navigator.clipboard.writeText(msg.content);toast('Copied to clipboard');}catch{toast('Unable to copy in this browser.');}};body.append(copy);}item.append(avatar,body);$('conversation').append(item);});
    if(busy && chat.id===busyChatId){const loading=document.createElement('div');loading.className='message assistant';loading.innerHTML='<div class="message-avatar">✳</div><div class="message-body"><div class="message-heading">Nura</div><div class="loading">Thinking ···</div></div>';$('conversation').append(loading);}
    $('conversation').scrollTop=$('conversation').scrollHeight;
  }
  function newChat(){if(busy){toast('Please wait for the current response.');return;}currentId=null;render();closeSidebar();$('messageInput').focus();}
  function closeSidebar(){$('sidebar').classList.remove('open');$('mobileOverlay').classList.remove('open');}
  function openSettings(){ $('provider').value=config.provider; $('apiKey').value=keyFor(config.provider);$('model').value=config.model;$('systemPrompt').value=config.systemPrompt;$('connectionMode').value=config.connectionMode || 'direct'; $('apiKey').type='password';$('toggleKey').textContent='Show';$('settingsModal').classList.remove('hidden');setTimeout(()=>$('provider').focus(),0); }
  function closeSettings(){$('settingsModal').classList.add('hidden');$('apiKey').value='';}
  $('settingsBtn').onclick=openSettings; $('connectBtn').onclick=openSettings; $('modelPicker').onclick=openSettings; $('closeSettings').onclick=closeSettings;
  $('settingsModal').onclick=e=>{if(e.target===$('settingsModal'))closeSettings();};
  $('provider').onchange=()=>{$('apiKey').value=keyFor($('provider').value);$('model').value=$('provider').value===config.provider?config.model:defaults[$('provider').value];};
  $('toggleKey').onclick=()=>{const shown=$('apiKey').type==='text';$('apiKey').type=shown?'password':'text';$('toggleKey').textContent=shown?'Show':'Hide';};
  $('clearKey').onclick=()=>{storeKey($('provider').value,'');$('apiKey').value='';updateStatus();toast('API key removed from this session.');};
  $('settingsForm').onsubmit=e=>{e.preventDefault();const provider=$('provider').value, model=$('model').value.trim(), key=$('apiKey').value.trim();if(!model){toast('Please enter a model.');return;}if(!storeKey(provider,key))return;config={provider,model,systemPrompt:$('systemPrompt').value.trim(),connectionMode:$('connectionMode').value};persist();updateStatus();closeSettings();toast(key?'Your workspace is ready.':'Settings saved. Add an API key to chat.');};
  $('newChat').onclick=newChat; $('historyAdd').onclick=newChat; $('navChat').onclick=()=>{closeSidebar();$('messageInput').focus();}; $('searchToggle').onclick=()=>{$('searchInput').classList.toggle('hidden');if(!$('searchInput').classList.contains('hidden'))$('searchInput').focus();else{$('searchInput').value='';renderHistory();}}; $('searchInput').oninput=renderHistory; $('menuBtn').onclick=()=>{$('sidebar').classList.add('open');$('mobileOverlay').classList.add('open');};$('mobileOverlay').onclick=closeSidebar;
  document.querySelectorAll('.suggestion').forEach(button=>button.onclick=()=>{$('messageInput').value=button.dataset.prompt;resize();$('messageInput').focus();});
  function resize(){const el=$('messageInput');el.style.height='44px';el.style.height=Math.min(el.scrollHeight,180)+'px';} $('messageInput').oninput=resize;
  $('messageInput').onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();$('chatForm').requestSubmit();}};
  document.addEventListener('keydown',e=>{if(e.key==='Escape'){closeSettings();closeSidebar();}if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==='k'){e.preventDefault();newChat();}});
  async function requestChat(settings, key, messages) {
    const {provider,model,systemPrompt,connectionMode}=settings;
    const agentClaude=provider==='agentrouter' && model.toLowerCase().startsWith('claude-');
    let url, headers={'Content-Type':'application/json'}, payload;
    if(connectionMode==='relay') { url='/api/chat'; payload={provider,apiKey:key,model,systemPrompt,messages}; }
    else if(provider==='openai'||provider==='openrouter'||(provider==='agentrouter'&&!agentClaude)) { url=provider==='agentrouter'?'https://agentrouter.org/v1/chat/completions':provider==='openai'?'https://api.openai.com/v1/chat/completions':'https://openrouter.ai/api/v1/chat/completions';headers.Authorization='Bearer '+key;payload={model,messages:[...(systemPrompt?[{role:'system',content:systemPrompt}]:[]),...messages]}; }
    else if(provider==='anthropic'||agentClaude) {url=agentClaude?'https://agentrouter.org/v1/messages':'https://api.anthropic.com/v1/messages';if(agentClaude)headers.Authorization='Bearer '+key;else {headers['x-api-key']=key;headers['anthropic-dangerous-direct-browser-access']='true';}headers['anthropic-version']='2023-06-01';payload={model,max_tokens:4096,messages};if(systemPrompt)payload.system=systemPrompt;}
    else {url='https://generativelanguage.googleapis.com/v1beta/models/'+encodeURIComponent(model)+':generateContent';headers['x-goog-api-key']=key;payload={contents:messages.map(m=>({role:m.role==='assistant'?'model':'user',parts:[{text:m.content}]}))};if(systemPrompt)payload.systemInstruction={parts:[{text:systemPrompt}]};}
    let response;try{response=await fetch(url,{method:'POST',headers,body:JSON.stringify(payload)});}catch{throw new Error(connectionMode==='relay'?'Could not reach the app server.':'Could not reach the provider from your browser. Check your connection and whether the provider allows browser access.');}
    let data;try{data=await response.json();}catch{throw new Error('The provider returned an unexpected response. It may be blocking browser access.');}
    if(!response.ok){let message=typeof data.error==='string'?data.error:data.error?.message || 'Request failed.';throw new Error(String(message).split(key).join('[redacted]').slice(0,500));}
    if(connectionMode==='relay')return data;
    if(provider==='openai'||provider==='openrouter'||(provider==='agentrouter'&&!agentClaude))return {content:data.choices?.[0]?.message?.content};
    if(provider==='anthropic'||agentClaude)return {content:(data.content||[]).filter(part=>part.type==='text').map(part=>part.text).join('\n')};
    return {content:(data.candidates?.[0]?.content?.parts||[]).map(part=>part.text||'').join('\n')};
  }
  $('chatForm').onsubmit=async e=>{
    e.preventDefault(); const text=$('messageInput').value.trim();if(!text||busy)return;const key=keyFor(config.provider);if(!key){toast('Connect an API key to start chatting.');openSettings();return;}
    let chat=currentChat();if(!chat){chat={id:crypto.randomUUID ? crypto.randomUUID() : String(Date.now()),title:text.slice(0,42)+(text.length>42?'…':''),messages:[]};chats.unshift(chat);currentId=chat.id;}
    const chatId=chat.id, requestConfig={...config};chat.messages.push({role:'user',content:text});$('messageInput').value='';resize();busy=true;busyChatId=chatId;$('sendBtn').disabled=true;persist();render();
    try { const data = await requestChat(requestConfig, key, chat.messages.map(({role,content})=>({role,content})));if(typeof data.content!=='string'||!data.content.trim())throw new Error('The provider returned an empty response.');const target=chats.find(c=>c.id===chatId);if(target)target.messages.push({role:'assistant',content:data.content,model:requestConfig.model}); }
    catch(error){const target=chats.find(c=>c.id===chatId);if(target && target.messages.at(-1)?.role==='user')target.messages.pop();if(target&&!target.messages.length){chats=chats.filter(c=>c.id!==chatId);if(currentId===chatId)currentId=null;}if(currentId===chatId||currentId===null){$('messageInput').value=text;resize();}toast(error.message||'Could not connect. Please try again.');}
    finally{busy=false;busyChatId=null;$('sendBtn').disabled=false;persist();render();}
  };
  updateStatus();render();
})();
