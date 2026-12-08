let apps = [], categories = [], groups = [], selectedCategory = "all", selectedGroup = "all", embyTimer = null;
let panelEditMode = false, dragAppId = null, dragCategoryId = null;
let draftAppOrder = null, draftCategoryOrder = null, draftAppChanges = new Map();
let backgroundSettings = {enabled:false, url:"", opacity:0.35};
let appearanceSettings = {card_opacity:0.90, card_blur:6, background_blur:2, background_dim:0.55};
let currentTheme = localStorage.getItem("mdkdv-theme") === "light" ? "light" : "dark";
let fixedCategory = "";
let deferredPwaInstallPrompt = null;
let selectedAppsForExport = new Set();
let bulkSelectMode = false;
let bulkSelectedAppIds = new Set();
let activeAppView = 'dashboard';
let dockerContainers = [];
let dockerRefreshTimer = null;
let dockerLoading = false;
let serverRefreshTimer = null;
let serverHistoryPeriod = '1h';
let serverHistoryPoints = [];
let serverHistoryRequest = 0;
let composeOriginalContent = '';
let composeServerHash = '';
let composeValidatedContent = null;
let composeBusy = false;
let composeProjectId = 'opt';
let composeProjects = [];



let tileLayout = localStorage.getItem("mdkdv-tile-layout") === "vertical" ? "vertical" : "horizontal";

function applyTileLayout(layout, persist = false){
  tileLayout = layout === "vertical" ? "vertical" : "horizontal";
  const dashboard = document.getElementById("dashboard");
  if(dashboard){
    dashboard.classList.toggle("layout-horizontal", tileLayout === "horizontal");
    dashboard.classList.toggle("layout-vertical", tileLayout === "vertical");
  }
  const horizontal = document.getElementById("tileLayoutHorizontal");
  const vertical = document.getElementById("tileLayoutVertical");
  if(horizontal){
    horizontal.classList.toggle("active", tileLayout === "horizontal");
    horizontal.setAttribute("aria-pressed", tileLayout === "horizontal" ? "true" : "false");
  }
  if(vertical){
    vertical.classList.toggle("active", tileLayout === "vertical");
    vertical.setAttribute("aria-pressed", tileLayout === "vertical" ? "true" : "false");
  }
  if(persist) localStorage.setItem("mdkdv-tile-layout", tileLayout);
}

function setTileLayout(layout){
  applyTileLayout(layout, true);
}

function applyTheme(theme, persist = true){
  currentTheme = theme === 'light' ? 'light' : 'dark';
  document.documentElement.dataset.theme = currentTheme;
  const btn = document.getElementById('themeToggle');
  if(btn){
    btn.textContent = currentTheme === 'dark' ? '☀️ Светлая' : '🌙 Тёмная';
    btn.setAttribute('aria-label', currentTheme === 'dark' ? 'Переключить на светлую тему' : 'Переключить на тёмную тему');
  }
  const select = document.getElementById('themeSelect');
  if(select) select.value = currentTheme;
  if(persist){ localStorage.setItem('mdkdv-theme', currentTheme); persistTheme(); }
}

function toggleTheme(){applyTheme(currentTheme === 'dark' ? 'light' : 'dark');}

async function persistTheme(){
  try{
    await fetch('/api/preferences',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({theme:currentTheme})});
  }catch(e){console.error(e)}
}


function applyAppearance(settings = appearanceSettings, syncControls = false){
  appearanceSettings = {
    card_opacity: Math.max(0.45, Math.min(1, Number(settings?.card_opacity ?? 0.90))),
    card_blur: Math.max(0, Math.min(20, Number(settings?.card_blur ?? 6))),
    background_blur: Math.max(0, Math.min(12, Number(settings?.background_blur ?? 2))),
    background_dim: Math.max(0, Math.min(0.85, Number(settings?.background_dim ?? 0.55)))
  };
  const root=document.documentElement;
  root.style.setProperty('--dashboard-bg-blur', `${appearanceSettings.background_blur}px`);
  root.style.setProperty('--dashboard-bg-dim', appearanceSettings.background_dim);
  root.style.setProperty('--dashboard-card-opacity', appearanceSettings.card_opacity);
  root.style.setProperty('--dashboard-card-blur', `${appearanceSettings.card_blur}px`);

  // Принудительно применяем параметры к уже отрисованным плиткам.
  // Это гарантирует мгновенное обновление без перерисовки Dashboard.
  const cardRgb = getComputedStyle(root).getPropertyValue('--card-rgb').trim() || '25,29,39';
  document.querySelectorAll('.app-card').forEach(card => {
    card.style.setProperty('background-color', `rgba(${cardRgb}, ${appearanceSettings.card_opacity})`);
    card.style.setProperty('backdrop-filter', `blur(${appearanceSettings.card_blur}px)`);
    card.style.setProperty('-webkit-backdrop-filter', `blur(${appearanceSettings.card_blur}px)`);
  });

  if(syncControls) syncAppearanceControls();
}

function applyBackground(settings){
  backgroundSettings = {
    enabled: !!settings?.enabled,
    url: settings?.url || '',
    opacity: 1
  };
  const root=document.documentElement;
  // Прозрачность самого изображения больше не настраивается отдельно.
  // Единственный регулятор затемнения находится в разделе «Внешний вид панели».
  root.style.setProperty('--dashboard-bg-opacity', backgroundSettings.enabled && backgroundSettings.url ? 1 : 0);
  const el=document.getElementById('backgroundImage');
  if(el){
    el.style.backgroundImage = backgroundSettings.enabled && backgroundSettings.url ? `url("${String(backgroundSettings.url).replaceAll('"','%22')}")` : 'none';
  }
  const preview=document.getElementById('backgroundPreview');
  if(preview){
    if(backgroundSettings.enabled && backgroundSettings.url){
      preview.style.backgroundImage=`url("${String(backgroundSettings.url).replaceAll('"','%22')}")`;
      preview.classList.add('has-background');
      preview.innerHTML='<span>Текущий фон</span>';
    }else{
      preview.style.backgroundImage='none';
      preview.classList.remove('has-background');
      preview.innerHTML='<span>Фон не установлен</span>';
    }
  }
}

async function loadBackgroundConfig(){
  try{
    const r=await fetch('/api/background',{cache:'no-store'});
    const data=await r.json();
    backgroundSettings=data;
    applyBackground(data);
  }catch(e){console.error(e)}
}

async function loadAppearanceConfig(){
  try{
    const r=await fetch('/api/appearance',{cache:'no-store'});
    const data=await r.json();
    applyAppearance(data, true);
    applyBackground(backgroundSettings);
  }catch(e){console.error(e)}
}

function syncAppearanceControls(){
  const values={
    cardOpacity: Math.round(Number(appearanceSettings.card_opacity)*100),
    cardBlur: Number(appearanceSettings.card_blur),
    backgroundBlur: Number(appearanceSettings.background_blur),
    backgroundDim: Math.round(Number(appearanceSettings.background_dim)*100)
  };
  for(const [id,value] of Object.entries(values)){
    const el=document.getElementById(id);
    const out=document.getElementById(`${id}Value`);
    if(el)el.value=value;
    if(out)out.textContent=id==='cardOpacity'||id==='backgroundDim'?`${value}%`:`${value} px`;
  }
}

function previewAppearanceControl(kind,value){
  const n=Number(value);
  if(kind==='cardOpacity')appearanceSettings.card_opacity=n/100;
  if(kind==='cardBlur')appearanceSettings.card_blur=n;
  if(kind==='backgroundBlur')appearanceSettings.background_blur=n;
  if(kind==='backgroundDim')appearanceSettings.background_dim=n/100;
  applyAppearance(appearanceSettings, true);
}

async function saveAppearanceSettings(){
  try{
    const r=await fetch('/api/appearance',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(appearanceSettings)});
    const data=await r.json();
    if(!r.ok)throw new Error(data.detail||'Не удалось сохранить внешний вид');
    applyAppearance(data, true);
    applyBackground(backgroundSettings);
    alert('Настройки внешнего вида сохранены.');
  }catch(e){alert(e.message)}
}

async function uploadBackgroundFile(event){
  const file=event.target.files?.[0];
  event.target.value='';
  if(!file)return;
  try{
    const form=new FormData(); form.append('file',file);
    const r=await fetch('/api/background/upload',{method:'POST',body:form});
    const data=await r.json();
    if(!r.ok)throw new Error(data.detail||'Не удалось загрузить фон');
    backgroundSettings.url=data.url;
    backgroundSettings.enabled=true;
    backgroundSettings.opacity=1;
    applyBackground(backgroundSettings);
    alert('Фоновое изображение загружено. Нажмите «Сохранить фон».');
  }catch(e){alert(e.message)}
}

async function importBackgroundFromUrl(){
  const input=document.getElementById('backgroundUrl');
  const url=input?.value.trim();
  if(!url){alert('Укажите URL изображения');return}
  try{
    const r=await fetch('/api/background/from-url',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url})});
    const data=await r.json();
    if(!r.ok)throw new Error(data.detail||'Не удалось скачать фон');
    backgroundSettings.url=data.url;
    backgroundSettings.enabled=true;
    backgroundSettings.opacity=1;
    applyBackground(backgroundSettings);
    input.value='';
    alert('Фон загружен. Нажмите «Сохранить фон».');
  }catch(e){alert(e.message)}
}

async function saveBackgroundSettings(){
  backgroundSettings.opacity = 1;
  try{
    const r=await fetch('/api/background',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(backgroundSettings)});
    const data=await r.json();
    if(!r.ok)throw new Error(data.detail||'Не удалось сохранить фон');
    applyBackground(data);
  }catch(e){alert(e.message)}
}

async function removeBackgroundImage(){
  if(!confirm('Удалить фоновое изображение?'))return;
  backgroundSettings.opacity = 1;
  try{
    const r=await fetch('/api/background',{method:'DELETE'});
    const data=await r.json();
    if(!r.ok)throw new Error(data.detail||'Не удалось удалить фон');
    applyBackground(data);
  }catch(e){alert(e.message)}
}

function renderEmbyStatus(data){
  const panel = document.getElementById('embyPanel');
  if(!panel) return;
  if(!data || data.configured === false || data.enabled === false){
    panel.classList.add('hidden');
    panel.innerHTML='';
    return;
  }
  panel.classList.remove('hidden');
  const checked=data.checked_at ? new Date(data.checked_at).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit',second:'2-digit'}) : '';
  if(!data.online){
    panel.innerHTML = `<div class="emby-header"><div><div class="emby-title"><span class="status-dot offline"></span> 📺 ${escapeHtml(data.name || 'Emby')}</div><div class="emby-subtitle">Сервер недоступен${checked?' · проверено '+checked:''}</div></div><button type="button" onclick="loadEmbyStatus()">↻ Обновить</button></div><div class="emby-offline"><div><strong>Офлайн</strong><div>${escapeHtml(data.error || 'Нет соединения с Emby')}</div></div></div>`;
    return;
  }
  const players = Array.isArray(data.players) ? data.players : [];
  const playerHtml = players.length ? players.map(p=>{
    const title=p.title||'Воспроизведение';
    const series=p.series?` · ${escapeHtml(p.series)}`:'';
    const method=p.play_method?` · ${escapeHtml(p.play_method)}`:'';
    const progress=Math.max(0,Math.min(100,Number(p.percent)||0));
    return `<div class="emby-player"><span class="status-dot online"></span><div class="emby-player-main"><strong>${escapeHtml(p.user)}</strong><span>${escapeHtml(title)}${series}</span><small>${escapeHtml(p.device)}${p.transcoding?' · Транскодирование':''}${p.paused?' · Пауза':''}${method}</small><div class="emby-progress"><i style="width:${progress}%"></i></div></div><span class="emby-percent">${Math.round(progress)}%</span></div>`;
  }).join('') : '<div class="emby-empty">Сейчас никто не смотрит</div>';
  panel.innerHTML = `<div class="emby-header"><div><div class="emby-title"><span class="status-dot online"></span> ${escapeHtml(data.server_name || data.name || 'Emby')}</div><div class="emby-subtitle">Emby ${escapeHtml(data.version || '')}${data.latency_ms!=null?' · '+data.latency_ms+' ms':''}${checked?' · '+checked:''}</div></div><button type="button" onclick="loadEmbyStatus()">↻ Обновить</button></div><div class="emby-stats"><div><strong>${data.sessions||0}</strong><span>сессий</span></div><div><strong>${data.playing||0}</strong><span>смотрят</span></div><div><strong>${data.transcoding||0}</strong><span>транскод.</span></div><div><strong>${data.users||0}</strong><span>пользователей</span></div></div><div class="emby-players">${playerHtml}</div>`;
}
async function loadEmbyStatus(){
  try{
    const r=await fetch('/api/emby/status',{cache:'no-store'});
    const data=await r.json();
    renderEmbyStatus(data);
  }catch(e){
    renderEmbyStatus({configured:true,enabled:true,online:false,name:'Emby',error:'Ошибка запроса к Dashboard'});
  }
}

async function testEmbyConnection(){
  const box=document.getElementById('embyTestResult');
  if(box)box.textContent='Проверяем подключение...';
  try{
    const r=await fetch('/api/emby/test',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url:document.getElementById('embyUrl')?.value.trim()||'',api_key:document.getElementById('embyApiKey')?.value.trim()||''})});
    const data=await r.json();
    if(!r.ok)throw new Error(data.detail||'Не удалось проверить подключение');
    if(box)box.textContent=data.online?`✅ ${data.server_name||'Emby'} · ${data.version||''}${data.latency_ms!=null?' · '+data.latency_ms+' ms':''}`:`❌ ${data.error||'Emby недоступен'}`;
  }catch(e){if(box)box.textContent=`❌ ${e.message}`}
}
function startEmbyPolling(){
  loadEmbyStatus();
  if(embyTimer)clearInterval(embyTimer);
  embyTimer=setInterval(loadEmbyStatus, 15000);
}


async function loadEmbyConfig(){
  try{
    const r=await fetch('/api/emby/config');
    const data=await r.json();
    const name=document.getElementById('embyName');
    const url=document.getElementById('embyUrl');
    const key=document.getElementById('embyApiKey');
    const enabled=document.getElementById('embyEnabled');
    if(name)name.value=data.name||'Emby';
    if(url)url.value=data.url||'';
    if(key)key.value='';
    if(enabled)enabled.checked=data.enabled!==false;
    const hint=document.getElementById('embyKeyHint');
    if(hint)hint.textContent=data.configured?'API ключ сохранён. Оставьте поле пустым, чтобы не менять его.':'API ключ нужен для получения статуса сервера.';
  }catch(e){ console.error(e); }
}

async function saveEmbyConfig(){
  const name=document.getElementById('embyName')?.value.trim()||'Emby';
  const url=document.getElementById('embyUrl')?.value.trim()||'';
  const api_key=document.getElementById('embyApiKey')?.value.trim()||'';
  const enabled=!!document.getElementById('embyEnabled')?.checked;
  try{
    const r=await fetch('/api/emby/config',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({name,url,api_key,enabled})});
    const data=await r.json();
    if(!r.ok)throw new Error(data.detail||'Не удалось сохранить настройки Emby');
    const hint=document.getElementById('embyKeyHint');
    if(hint)hint.textContent='Настройки сохранены. API ключ хранится на сервере Dashboard и не экспортируется.';
    await loadEmbyStatus();
  }catch(e){alert(e.message)}
}

async function loadPreferences(){
  try{
    const r=await fetch('/api/preferences',{cache:'no-store'});
    if(!r.ok)return;
    const data=await r.json();
    if(data?.theme==='light'||data?.theme==='dark'){
      currentTheme=data.theme;
      localStorage.setItem('mdkdv-theme', currentTheme);
      applyTheme(currentTheme,false);
    }
    fixedCategory=String(data?.fixed_category||'');
  }catch(e){console.error(e)}
}

async function loadData(){
  const [cr, gr, ar] = await Promise.all([
    fetch('/api/categories', {cache:'no-store'}),
    fetch('/api/groups', {cache:'no-store'}),
    fetch('/api/apps', {cache:'no-store'})
  ]);
  const categoryData = await cr.json().catch(()=>[]);
  const groupData = await gr.json().catch(()=>[]);
  const appData = await ar.json().catch(()=>[]);
  if(!cr.ok) throw new Error(categoryData?.detail || `Ошибка загрузки категорий (${cr.status})`);
  if(!gr.ok) throw new Error(groupData?.detail || `Ошибка загрузки групп (${gr.status})`);
  if(!ar.ok) throw new Error(appData?.detail || `Ошибка загрузки приложений (${ar.status})`);
  categories = Array.isArray(categoryData) ? categoryData.map(c=>({
    ...c,
    id:Number(c.id),
    name:String(c.name ?? ''),
    icon:String(c.icon ?? '📁'),
    sort_order:Number(c.sort_order ?? 0),
    app_count:Number(c.app_count ?? 0),
    group_count:Number(c.group_count ?? 0)
  })) : [];
  groups = Array.isArray(groupData) ? groupData.map(g=>({
    ...g,
    id:Number(g.id),
    category_id:Number(g.category_id),
    name:String(g.name ?? ''),
    icon:String(g.icon ?? '📂'),
    sort_order:Number(g.sort_order ?? 0)
  })) : [];
  apps = Array.isArray(appData) ? appData.map(a => ({
    ...a,
    id:Number(a.id),
    name:String(a.name ?? ''),
    url:String(a.url ?? ''),
    description:String(a.description ?? ''),
    category_id:Number(a.category_id),
    group_id:a.group_id===null||a.group_id===undefined?null:Number(a.group_id),
    icon:String(a.icon ?? '🚀'),
    favorite:Boolean(a.favorite),
    open_mode: a.open_mode === 'embedded' ? 'embedded' : 'external',
    size:['mini','small','medium','wide','tall','large','xl','hero'].includes(a.size)?a.size:'medium',
    tile_bg_mode: ['default','color','image'].includes(a.tile_bg_mode) ? a.tile_bg_mode : 'default',
    tile_bg_value: String(a.tile_bg_value || '').trim(),
    tile_bg_scale: Math.round(clampNumber(a.tile_bg_scale,50,200,100))
  })) : [];
  const currentAppIds = new Set(apps.map(app => Number(app.id)));
  bulkSelectedAppIds.forEach(id => { if (!currentAppIds.has(Number(id))) bulkSelectedAppIds.delete(id); });
  if(fixedCategory){
    if(fixedCategory==='all') selectedCategory='all';
    else if(fixedCategory==='favorites') selectedCategory='favorites';
    else if(/^\d+$/.test(fixedCategory) && categories.some(c=>c.id===Number(fixedCategory))) selectedCategory=Number(fixedCategory);
    else { fixedCategory=''; selectedCategory='all'; }
  } else if(selectedCategory !== "all" && selectedCategory !== "favorites" && !categories.some(c => c.id === selectedCategory)) selectedCategory = "all";
  if(typeof selectedCategory === 'number' && selectedGroup !== 'all' && !groups.some(g=>g.id===selectedGroup && g.category_id===selectedCategory)) selectedGroup='all';
  if(selectedCategory==='all' || selectedCategory==='favorites') selectedGroup='all';
  renderCategories();
  renderGroupBar();
  renderApps();
  fillCategorySelect();
  fillGroupSelect();
  populateFixedCategorySelect();
  populateBulkCategorySelect();
  updateBulkControls();
}

function renderCategories(){
  const nav = document.getElementById('categories');
  if(!nav)return;
  const ordered = panelEditMode && Array.isArray(draftCategoryOrder)
    ? draftCategoryOrder.map(id=>categories.find(c=>c.id===id)).filter(Boolean)
    : [...categories].sort((a,b)=>(Number(a.sort_order||0)-Number(b.sort_order||0))||(a.id-b.id));
  nav.classList.toggle('category-editing',panelEditMode);
  nav.innerHTML = `
    <button class="category ${selectedCategory==='all'?'active':''}" onclick="selectCategory('all')">🏠 Все <span class="count">${apps.length}</span></button>
    <button class="category ${selectedCategory==='favorites'?'active':''}" onclick="selectCategory('favorites')">⭐ Избранное <span class="count">${apps.filter(a=>a.favorite).length}</span></button>
    ${ordered.map(c=>{
      const drag = panelEditMode ? ` draggable="true" ondragstart="dragStartCategory(event,${c.id})" ondragover="dragOverCategory(event)" ondragleave="dragLeaveCategory(event)" ondrop="dropCategory(event,${c.id})" ondragend="dragEndCategory(event)"` : '';
      const grip = panelEditMode ? '<span class="category-grip" title="Перетащить">⠿</span>' : '';
      return `<button class="category ${selectedCategory===c.id?'active':''}${panelEditMode?' category-editing-item':''}" data-category-id="${c.id}" onclick="selectCategory(${c.id})"${drag}>${grip}${iconHtml(c.icon,'category-icon')} ${escapeHtml(c.name)} <span class="count">${c.app_count}</span></button>`;
    }).join('')}`;
}

function selectCategory(id){selectedCategory=id;selectedGroup='all';renderCategories();renderGroupBar();fillGroupSelect();renderApps()}

function renderGroupBar(){
  const bar=document.getElementById('groupsBar');
  if(!bar)return;
  const visible=typeof selectedCategory==='number' ? groups.filter(g=>g.category_id===selectedCategory).sort((a,b)=>(a.sort_order-b.sort_order)||(a.id-b.id)) : [];
  if(!visible.length){bar.classList.add('hidden');bar.innerHTML='';return;}
  bar.classList.remove('hidden');
  bar.innerHTML=`<button class="group-filter ${selectedGroup==='all'?'active':''}" onclick="selectGroup('all')">Все группы <span class="count">${apps.filter(a=>a.category_id===selectedCategory).length}</span></button>${visible.map(g=>`<button class="group-filter ${selectedGroup===g.id?'active':''}" onclick="selectGroup(${g.id})">${iconHtml(g.icon,'group-icon')} ${escapeHtml(g.name)} <span class="count">${apps.filter(a=>a.group_id===g.id).length}</span></button>`).join('')}`;
}

function selectGroup(id){selectedGroup=id;renderGroupBar();renderApps()}

function renderApps(){
  const q=(document.getElementById('search')?.textContent||'').toLowerCase().trim();
  if(panelEditMode && q) cancelPanelEditMode();
  const filtered=apps.filter(a=>{
    const cat=selectedCategory==='all'||(selectedCategory==='favorites'&&a.favorite)||a.category_id===selectedCategory;
    const group=selectedGroup==='all'||a.group_id===selectedGroup;
    const s=a.name.toLowerCase().includes(q)||a.description.toLowerCase().includes(q)||a.url.toLowerCase().includes(q);
    return cat&&group&&s;
  });
  const d=document.getElementById('dashboard');
  const qHint=panelEditMode ? '<div class="order-edit-note">✏️ Режим редактирования: перетаскивайте приложения и категории. Нажмите «Сохранить макет».</div>' : '';
  const orderedFiltered = panelEditMode && Array.isArray(draftAppOrder)
    ? draftAppOrder.map(id=>apps.find(a=>a.id===id)).filter(Boolean).filter(a=>filtered.some(f=>f.id===a.id))
    : filtered;

  if(!orderedFiltered.length){d.innerHTML='<div class="empty">В этой группе пока нет приложений</div>';updateBulkControls();return;}

  const section=(title,list)=>`<div class="group"><div class="group-title">${escapeHtml(title)}</div><div class="grid ${panelEditMode?'edit-grid':''}">${list.map(appCard).join('')}</div></div>`;
  if(typeof selectedCategory==='number'){
    const groupList=groups.filter(g=>g.category_id===selectedCategory).sort((a,b)=>(a.sort_order-b.sort_order)||(a.id-b.id));
    const parts=[];
    if(selectedGroup==='all'){
      const ungrouped=orderedFiltered.filter(a=>a.group_id===null);
      if(ungrouped.length)parts.push(section('Без группы',ungrouped));
      for(const g of groupList){const list=orderedFiltered.filter(a=>a.group_id===g.id);if(list.length)parts.push(section(`${g.icon} ${g.name}`,list));}
    }else{
      parts.push(section(currentTitle(),orderedFiltered));
    }
    d.innerHTML=qHint+parts.join('');
  }else{
    d.innerHTML=`<div class="group"><div class="group-title">${escapeHtml(currentTitle())}</div><div class="grid ${panelEditMode?'edit-grid':''}">${orderedFiltered.map(appCard).join('')}</div></div>`;
  }
  updateBulkControls();
}

function currentTitle(){if(selectedCategory==='all')return'Все приложения';if(selectedCategory==='favorites')return'Избранное';if(selectedGroup!=='all')return groups.find(g=>g.id===selectedGroup)?.name||'';return categories.find(c=>c.id===selectedCategory)?.name||''}

function clampNumber(value,min,max,fallback){
  const n=Number(value);
  if(!Number.isFinite(n))return fallback;
  return Math.max(min,Math.min(max,n));
}

function hexToRgb(value){
  const m=String(value||'').trim().match(/^#([0-9a-f]{6})$/i);
  if(!m)return null;
  const hex=m[1];
  return `${parseInt(hex.slice(0,2),16)},${parseInt(hex.slice(2,4),16)},${parseInt(hex.slice(4,6),16)}`;
}

function safeCssColor(value){
  return /^#[0-9a-f]{6}$/i.test(String(value||'')) ? String(value) : '#ffffff';
}

function safeCssUrl(value){
  return String(value||'').replaceAll('\\','%5C').replaceAll('"','%22').replaceAll("'",'%27').replaceAll('\n','').replaceAll('\r','');
}

function tileStyle(a){
  const opacity=clampNumber(a.tile_opacity,0.45,1,0.90);
  const blur=clampNumber(a.tile_blur,0,20,6);
  const iconSize=clampNumber(a.tile_icon_size,24,96,48);
  const titleSize=clampNumber(a.tile_title_size,12,28,17);
  const titleColor=/^#[0-9a-f]{6}$/i.test(String(a.tile_title_color||''))?String(a.tile_title_color):'#ffffff';
  const descriptionColor=/^#[0-9a-f]{6}$/i.test(String(a.tile_description_color||''))?String(a.tile_description_color):'#cbd5e1';
  const urlColor=/^#[0-9a-f]{6}$/i.test(String(a.tile_url_color||''))?String(a.tile_url_color):'#94a3b8';
  const bgMode=['default','color','image'].includes(a.tile_bg_mode)?a.tile_bg_mode:'default';
  const bgValue=String(a.tile_bg_value||'').trim();
  const bgScale=Math.round(clampNumber(a.tile_bg_scale,50,200,100));
  const rgb=getComputedStyle(document.documentElement).getPropertyValue('--card-rgb').trim()||'25,29,39';
  let backgroundColor=`rgba(${rgb},${opacity})`;
  let imageVars='--tile-bg-image:none;--tile-bg-opacity:1;--tile-bg-size:100%;';
  if(bgMode==='color'){
    const colorRgb=hexToRgb(bgValue)||rgb;
    backgroundColor=`rgba(${colorRgb},${opacity})`;
  }else if(bgMode==='image' && bgValue){
    imageVars=`--tile-bg-image:url("${safeCssUrl(bgValue)}");--tile-bg-opacity:${opacity};--tile-bg-scale:${bgScale/100};`;
    backgroundColor=`rgba(${rgb},1)`;
  }
  return `style="background-color:${backgroundColor};backdrop-filter:blur(${blur}px);-webkit-backdrop-filter:blur(${blur}px);--tile-blur:${blur}px;--tile-icon-size:${iconSize}px;--tile-title-size:${titleSize}px;--tile-title-color:${safeCssColor(titleColor)};--tile-description-color:${safeCssColor(descriptionColor)};--tile-url-color:${safeCssColor(urlColor)};${imageVars}"`;
}

function appCard(a){
  const size = ['mini','small','medium','wide','tall','large','xl','hero'].includes(a.size) ? a.size : 'medium';
  const dragAttrs = panelEditMode ? `draggable="true" ondragstart="dragStartApp(event,${a.id})" ondragover="dragOverApp(event)" ondragleave="dragLeaveApp(event)" ondrop="dropApp(event,${a.id})" ondragend="dragEndApp(event)"` : '';
  const dragHandle = panelEditMode ? '<span class="drag-handle" title="Перетащить">⠿</span>' : '';
  const moveActions = panelEditMode ? `<button title="Переместить вверх" onclick="moveAppByStep(event,${a.id},-1)">↑</button><button title="Переместить вниз" onclick="moveAppByStep(event,${a.id},1)">↓</button>` : '';
  const editorActions = panelEditMode ? `<button title="Размер" onclick="quickResizeApp(event,${a.id})">📐</button><button title="Дублировать" onclick="duplicateApp(event,${a.id})">📋</button>` : '';
  const description = String(a.description||'').trim();
  const url = String(a.url||'').trim();
  const showDescription = a.tile_show_description === undefined ? true : !!a.tile_show_description;
  const showUrl = !!a.tile_show_url;
  const details = [];
  if(showDescription && description)details.push(`<div class="app-description">${escapeHtml(description)}</div>`);
  if(showUrl && url)details.push(`<div class="app-url">${escapeHtml(url)}</div>`);
  const bgValue=String(a.tile_bg_value||'').trim();
  const bgScale=Math.round(clampNumber(a.tile_bg_scale,50,200,100));
  const hasImageBg=a.tile_bg_mode==='image' && !!bgValue;
  const openBadge=a.open_mode==='embedded' ? '<span class="app-open-badge" title="Открывается внутри Dashboard">▣</span>' : '';
  const bgClass=hasImageBg?' tile-image-background':'';
  const tileBackground=hasImageBg ? `<img class="tile-background-layer" src="${escapeAttr(bgValue)}" alt="" aria-hidden="true" loading="eager" decoding="async" style="width:${bgScale}%;height:${bgScale}%;" onerror="this.style.display='none'">` : '';
  const bulkSelected=bulkSelectedAppIds.has(Number(a.id));
  const bulkClasses=`${bulkSelectMode?' bulk-selecting':''}${bulkSelected?' bulk-selected':''}`;
  const bulkSelector=bulkSelectMode?`<button type="button" class="bulk-card-select ${bulkSelected?'selected':''}" aria-label="${bulkSelected?'Снять выбор':'Выбрать'}: ${escapeAttr(a.name)}" aria-pressed="${bulkSelected?'true':'false'}" onclick="event.stopPropagation();toggleBulkAppSelection(${Number(a.id)})">${bulkSelected?'✓':'＋'}</button>`:'';
  const cardActions=bulkSelectMode?'':`<div class="actions" onclick="event.stopPropagation()">${moveActions}${editorActions}<button onclick="editApp(${a.id})">Изменить</button><button onclick="deleteApp(${a.id})">Удалить</button></div>`;
  return `<article class="app-card size-${size}${bgClass}${panelEditMode?' order-editing':''}${bulkClasses}" data-app-id="${a.id}" ${dragAttrs} ${tileStyle(a)} onclick="handleAppCardClick(event,${a.id})">
    ${tileBackground}
    ${bulkSelector}
    ${dragHandle}
    ${a.favorite?'<div class="favorite">⭐</div>':''}${openBadge}
    <div class="icon" style="width:${clampNumber(a.tile_icon_size,24,96,48)}px;height:${clampNumber(a.tile_icon_size,24,96,48)}px;font-size:${Math.max(18,Math.round(clampNumber(a.tile_icon_size,24,96,48)*.52))}px;"><div class="app-card-icon-wrap">${iconHtml(a.icon,'app-card-icon')}</div></div>
    <div class="app-name" style="font-size:${clampNumber(a.tile_title_size,12,28,17)}px;">${escapeHtml(a.name)}</div>
    ${details.join('')}
    ${cardActions}
  </article>`;
}

function toggleBulkSelectMode(force){
  const next=typeof force==='boolean'?force:!bulkSelectMode;
  if(next===bulkSelectMode)return;
  if(next&&panelEditMode)cancelPanelEditMode();
  bulkSelectMode=next;
  if(!bulkSelectMode)bulkSelectedAppIds.clear();
  const bar=document.getElementById('bulkActionsBar');
  if(bar)bar.classList.toggle('hidden',!bulkSelectMode);
  const button=document.getElementById('bulkSelectButton');
  if(button){button.textContent=bulkSelectMode?'☑ Выбор включён':'☑ Массово';button.classList.toggle('primary',bulkSelectMode);}
  const message=document.getElementById('bulkActionMessage');
  if(message)message.textContent='';
  renderApps();
}

function handleAppCardClick(event,id){
  if(bulkSelectMode){toggleBulkAppSelection(id);return;}
  openApp(id);
}

function toggleBulkAppSelection(id){
  const appId=Number(id);
  if(!Number.isInteger(appId)||!apps.some(app=>Number(app.id)===appId))return;
  if(bulkSelectedAppIds.has(appId))bulkSelectedAppIds.delete(appId);else bulkSelectedAppIds.add(appId);
  renderApps();
}

function getVisibleBulkAppIds(){
  return [...document.querySelectorAll('#dashboard .app-card')].map(card=>Number(card.dataset.appId)).filter(Number.isInteger);
}

function toggleBulkSelectVisible(checked){
  const visibleIds=getVisibleBulkAppIds();
  visibleIds.forEach(id=>{if(checked)bulkSelectedAppIds.add(id);else bulkSelectedAppIds.delete(id);});
  renderApps();
}

function clearBulkSelection(){
  bulkSelectedAppIds.clear();
  const message=document.getElementById('bulkActionMessage');
  if(message)message.textContent='Выбор снят.';
  renderApps();
}

function populateBulkCategorySelect(){
  const select=document.getElementById('bulkCategorySelect');
  if(!select)return;
  const current=select.value;
  select.innerHTML='<option value="">Выбрать категорию…</option>'+categories.map(category=>`<option value="${Number(category.id)}">${escapeHtml(category.icon||'📁')} ${escapeHtml(category.name)}</option>`).join('');
  if(categories.some(category=>String(category.id)===current))select.value=current;
}

function updateBulkControls(){
  const bar=document.getElementById('bulkActionsBar');
  if(bar)bar.classList.toggle('hidden',!bulkSelectMode);
  const selectedCount=bulkSelectedAppIds.size;
  const counter=document.getElementById('bulkSelectionCount');
  if(counter)counter.textContent=`Выбрано: ${selectedCount}`;
  const visibleIds=getVisibleBulkAppIds();
  const visibleSelected=visibleIds.filter(id=>bulkSelectedAppIds.has(id)).length;
  const selectVisible=document.getElementById('bulkSelectVisible');
  if(selectVisible){selectVisible.checked=visibleIds.length>0&&visibleSelected===visibleIds.length;selectVisible.indeterminate=visibleSelected>0&&visibleSelected<visibleIds.length;selectVisible.disabled=visibleIds.length===0;}
  for(const id of ['bulkMoveButton','bulkResizeButton','bulkDeleteButton']){
    const button=document.getElementById(id);if(button)button.disabled=selectedCount===0;
  }
  const bulkButton=document.getElementById('bulkSelectButton');
  if(bulkButton){bulkButton.textContent=bulkSelectMode?'☑ Выбор включён':'☑ Массово';bulkButton.classList.toggle('primary',bulkSelectMode);}
}

function setBulkActionMessage(message,isError=false){
  const target=document.getElementById('bulkActionMessage');
  if(target){target.textContent=message;target.classList.toggle('error',!!isError);}
}

async function bulkMoveSelectedApps(){
  const ids=[...bulkSelectedAppIds];
  if(!ids.length){setBulkActionMessage('Сначала выбери приложения.',true);return;}
  const categoryId=Number(document.getElementById('bulkCategorySelect')?.value||0);
  const category=categories.find(item=>Number(item.id)===categoryId);
  if(!category){setBulkActionMessage('Выбери целевую категорию.',true);return;}
  if(!confirm(`Перенести ${ids.length} приложений в категорию «${category.name}»? Группы будут сброшены только у приложений, которые переходят из другой категории.`))return;
  try{
    const response=await fetch('/api/apps/bulk-update',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ids,category_id:categoryId})});
    const result=await response.json().catch(()=>({}));
    if(!response.ok)throw new Error(result.detail||'Не удалось перенести приложения');
    bulkSelectedAppIds.clear();
    await loadData();
    setBulkActionMessage(`Готово: перенесено приложений — ${result.count||ids.length}.`);
  }catch(error){setBulkActionMessage(error.message||'Ошибка переноса.',true);}
}

async function bulkResizeSelectedApps(){
  const ids=[...bulkSelectedAppIds];
  if(!ids.length){setBulkActionMessage('Сначала выбери приложения.',true);return;}
  const size=String(document.getElementById('bulkSizeSelect')?.value||'medium');
  const names={mini:'мини',small:'маленький',medium:'стандартный',wide:'широкий',tall:'высокий',large:'большой',xl:'XL',hero:'герой'};
  try{
    const response=await fetch('/api/apps/bulk-update',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ids,size})});
    const result=await response.json().catch(()=>({}));
    if(!response.ok)throw new Error(result.detail||'Не удалось изменить размер плиток');
    bulkSelectedAppIds.clear();
    await loadData();
    setBulkActionMessage(`Готово: обновлён размер ${result.count||ids.length} плиток — ${names[size]||size}.`);
  }catch(error){setBulkActionMessage(error.message||'Ошибка изменения размера.',true);}
}

async function bulkDeleteSelectedApps(){
  const ids=[...bulkSelectedAppIds];
  if(!ids.length){setBulkActionMessage('Сначала выбери приложения.',true);return;}
  const names=ids.map(id=>apps.find(app=>Number(app.id)===id)?.name).filter(Boolean);
  const preview=names.slice(0,5).map(name=>`• ${name}`).join('\n');
  const suffix=names.length>5?`\n…и ещё ${names.length-5}`:'';
  if(!confirm(`Удалить ${ids.length} выбранных приложений? Это действие нельзя отменить.\n\n${preview}${suffix}`))return;
  try{
    const response=await fetch('/api/apps/bulk-delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ids})});
    const result=await response.json().catch(()=>({}));
    if(!response.ok)throw new Error(result.detail||'Не удалось удалить приложения');
    bulkSelectedAppIds.clear();
    await loadData();
    setBulkActionMessage(`Удалено приложений: ${result.count||ids.length}.`);
  }catch(error){setBulkActionMessage(error.message||'Ошибка удаления.',true);}
}

function openApp(id){
  if(panelEditMode)return;
  const a=apps.find(x=>x.id===id);
  if(!a || !a.url)return;
  if(a.open_mode==='embedded') openEmbeddedApp(a);
  else window.open(a.url,'_blank','noopener,noreferrer');
}

function openEmbeddedApp(a){
  const modal=document.getElementById('embeddedAppModal');
  const frame=document.getElementById('embeddedAppFrame');
  const title=document.getElementById('embeddedAppTitle');
  const external=document.getElementById('embeddedAppExternal');
  const loading=document.getElementById('embeddedAppLoading');
  if(!modal||!frame)return;
  title.textContent=a.name||'Приложение';
  external.href=a.url;
  loading.classList.add('hidden');
  modal.classList.remove('hidden');
  document.body.classList.add('embedded-open');
  frame.dataset.originalUrl=a.url;
  frame.src='about:blank';
  (async()=>{
    try{
      const r=await fetch('/api/embedded/session',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url:a.url})});
      const data=await r.json().catch(()=>({}));
      if(!r.ok)throw new Error(data.detail||'Не удалось открыть встроенное приложение');
      frame.src=data.url;
    }catch(e){
      loading.classList.add('hidden');
      alert(e.message);
    }
  })();
  // Some embedded apps (including login flows) do not reliably trigger the
  // expected load transition for the loading overlay. Never leave the overlay
  // stuck on top of a usable application.
  window.clearTimeout(window.__embeddedLoadTimeout);
  window.__embeddedLoadTimeout=window.setTimeout(embeddedFrameLoaded, 1500);
}

function closeEmbeddedApp(){
  window.clearTimeout(window.__embeddedLoadTimeout);
  const modal=document.getElementById('embeddedAppModal');
  const frame=document.getElementById('embeddedAppFrame');
  if(modal)modal.classList.add('hidden');
  if(frame)frame.src='about:blank';
  document.body.classList.remove('embedded-open');
}

function reloadEmbeddedApp(){
  const frame=document.getElementById('embeddedAppFrame');
  const loading=document.getElementById('embeddedAppLoading');
  if(!frame)return;
  const source=frame.dataset.originalUrl||'';
  loading?.classList.add('hidden');
  frame.src='about:blank';
  if(!source)return;
  fetch('/api/embedded/session',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url:source})})
    .then(r=>r.json().then(data=>({ok:r.ok,data})))
    .then(({ok,data})=>{if(!ok)throw new Error(data.detail||'Не удалось обновить встроенное приложение');frame.src=data.url;window.clearTimeout(window.__embeddedLoadTimeout);window.__embeddedLoadTimeout=window.setTimeout(embeddedFrameLoaded,1500);})
    .catch(e=>{loading?.classList.add('hidden');alert(e.message)});
}

function embeddedFrameLoaded(){
  document.getElementById('embeddedAppLoading')?.classList.add('hidden');
}

function handleEmbeddedEscape(event){
  if(event.key==='Escape' && !document.getElementById('embeddedAppModal')?.classList.contains('hidden')) closeEmbeddedApp();
}


function togglePanelEditMode(force){
  if(bulkSelectMode)toggleBulkSelectMode(false);
  if(typeof force==='boolean' && force===false){
    cancelPanelEditMode();
    return;
  }
  if(panelEditMode){ savePanelLayout(); return; }
  panelEditMode=true;
  draftAppOrder=apps.map(a=>a.id);
  draftCategoryOrder=[...categories].sort((a,b)=>(Number(a.sort_order||0)-Number(b.sort_order||0))||(a.id-b.id)).map(c=>c.id);
  draftAppChanges=new Map();
  updatePanelEditControls();
  renderCategories();
  renderApps();
}

function updatePanelEditControls(){
  const button=document.getElementById('panelEditButton');
  const cancel=document.getElementById('panelEditCancel');
  if(button){button.textContent=panelEditMode?'💾 Сохранить макет':'✏️ Редактировать';button.classList.toggle('primary',panelEditMode);}
  if(cancel)cancel.classList.toggle('hidden',!panelEditMode);
}

async function savePanelLayout(){
  if(!panelEditMode)return;
  try{
    for(const [id,change] of draftAppChanges.entries()){
      const a=apps.find(x=>x.id===id);
      if(!a)continue;
      const payload={
        name:a.name,url:a.url,description:a.description,category_id:a.category_id,group_id:a.group_id===null||a.group_id===undefined?null:Number(a.group_id),icon:a.icon,favorite:!!a.favorite,
        size:change.size||a.size,status_enabled:a.status_enabled!==false,
        tile_bg_mode:a.tile_bg_mode||'default',tile_bg_value:a.tile_bg_value||'',tile_bg_scale:Math.round(clampNumber(a.tile_bg_scale,50,200,100)),
        tile_opacity:Number.isFinite(Number(a.tile_opacity))?Number(a.tile_opacity):0.90,
        tile_blur:Number.isFinite(Number(a.tile_blur))?Number(a.tile_blur):6,
        tile_icon_size:Math.round(clampNumber(a.tile_icon_size,24,96,48)),
        tile_title_size:Math.round(clampNumber(a.tile_title_size,12,28,17)),
        tile_title_color:/^#[0-9a-f]{6}$/i.test(String(a.tile_title_color||''))?a.tile_title_color:'#ffffff',
        tile_description_color:/^#[0-9a-f]{6}$/i.test(String(a.tile_description_color||''))?a.tile_description_color:'#cbd5e1',
        tile_url_color:/^#[0-9a-f]{6}$/i.test(String(a.tile_url_color||''))?a.tile_url_color:'#94a3b8',
        tile_show_description:!(a.tile_show_description===false||a.tile_show_description===0||a.tile_show_description==="0"),
        tile_show_url:!!a.tile_show_url
      };
      const r=await fetch(`/api/apps/${id}`,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
      if(!r.ok)throw new Error((await r.json()).detail||`Не удалось сохранить размер приложения «${a.name}»`);
    }
    if(Array.isArray(draftAppOrder)){
      const r=await fetch('/api/apps/reorder',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ids:draftAppOrder})});
      if(!r.ok)throw new Error((await r.json()).detail||'Не удалось сохранить порядок приложений');
    }
    if(Array.isArray(draftCategoryOrder)){
      const r=await fetch('/api/categories/reorder',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ids:draftCategoryOrder})});
      if(!r.ok)throw new Error((await r.json()).detail||'Не удалось сохранить порядок категорий');
    }
    const appMap=new Map(apps.map(a=>[a.id,a]));
    apps=draftAppOrder.map(id=>appMap.get(id)).filter(Boolean);
    const catMap=new Map(categories.map(c=>[c.id,c]));
    categories=draftCategoryOrder.map(id=>catMap.get(id)).filter(Boolean).map((c,i)=>({...c,sort_order:i}));
    panelEditMode=false;draftAppOrder=null;draftCategoryOrder=null;draftAppChanges=new Map();dragAppId=null;dragCategoryId=null;
    updatePanelEditControls();renderCategories();renderApps();
    alert('Макет сохранён.');
  }catch(e){alert(e.message)}
}

function cancelPanelEditMode(){
  panelEditMode=false;draftAppOrder=null;draftCategoryOrder=null;draftAppChanges=new Map();dragAppId=null;dragCategoryId=null;
  updatePanelEditControls();renderCategories();renderApps();
}

function dragStartApp(event,id){
  if(!panelEditMode)return;
  dragAppId=id;event.dataTransfer.effectAllowed='move';event.dataTransfer.setData('text/plain',String(id));event.currentTarget.classList.add('dragging');
}
function dragOverApp(event){
  if(!panelEditMode||dragAppId===null)return;
  event.preventDefault();event.dataTransfer.dropEffect='move';
  const target=event.currentTarget;if(Number(target.dataset.appId)!==dragAppId)target.classList.add('drop-target');
}
function dragLeaveApp(event){event.currentTarget.classList.remove('drop-target');}
function dropApp(event,targetId){
  if(!panelEditMode||dragAppId===null)return;
  event.preventDefault();event.currentTarget.classList.remove('drop-target');
  const sourceId=dragAppId;dragAppId=null;if(sourceId===targetId)return;
  const grid=event.currentTarget.closest('.grid');if(!grid)return;
  const visibleIds=[...grid.querySelectorAll('.app-card')].map(el=>Number(el.dataset.appId));
  const sourceIndex=visibleIds.indexOf(sourceId),targetIndex=visibleIds.indexOf(targetId);
  if(sourceIndex<0||targetIndex<0)return;
  visibleIds.splice(sourceIndex,1);
  const rect=event.currentTarget.getBoundingClientRect();
  const after=event.clientX > rect.left+rect.width/2;
  const pos=visibleIds.indexOf(targetId)+(after?1:0);visibleIds.splice(pos,0,sourceId);
  const set=new Set(visibleIds);let cursor=0;
  draftAppOrder=draftAppOrder.map(id=>set.has(id)?visibleIds[cursor++]:id);
  renderApps();
}
function dragEndApp(event){event.currentTarget.classList.remove('dragging','drop-target');document.querySelectorAll('.app-card.drop-target').forEach(el=>el.classList.remove('drop-target'));dragAppId=null;}

function moveAppByStep(event,id,step){
  event.stopPropagation();if(!panelEditMode)return;
  const index=draftAppOrder.indexOf(id),next=index+step;if(index<0||next<0||next>=draftAppOrder.length)return;
  [draftAppOrder[index],draftAppOrder[next]]=[draftAppOrder[next],draftAppOrder[index]];renderApps();
}

function dragStartCategory(event,id){
  if(!panelEditMode)return;
  dragCategoryId=id;event.dataTransfer.effectAllowed='move';event.dataTransfer.setData('text/category',String(id));event.currentTarget.classList.add('dragging');
}
function dragOverCategory(event){
  if(!panelEditMode||dragCategoryId===null)return;event.preventDefault();event.dataTransfer.dropEffect='move';
  if(Number(event.currentTarget.dataset.categoryId||0)!==dragCategoryId)event.currentTarget.classList.add('drop-target');
}
function dragLeaveCategory(event){event.currentTarget.classList.remove('drop-target');}
function dropCategory(event,targetId){
  if(!panelEditMode||dragCategoryId===null)return;event.preventDefault();event.currentTarget.classList.remove('drop-target');
  const sourceId=dragCategoryId;dragCategoryId=null;if(sourceId===targetId)return;
  const visibleIds=draftCategoryOrder.slice();const si=visibleIds.indexOf(sourceId),ti=visibleIds.indexOf(targetId);if(si<0||ti<0)return;
  visibleIds.splice(si,1);const rect=event.currentTarget.getBoundingClientRect();const after=event.clientX>rect.left+rect.width/2;visibleIds.splice(visibleIds.indexOf(targetId)+(after?1:0),0,sourceId);
  draftCategoryOrder=visibleIds;renderCategories();
}
function dragEndCategory(event){event.currentTarget.classList.remove('dragging','drop-target');document.querySelectorAll('.category.drop-target').forEach(el=>el.classList.remove('drop-target'));dragCategoryId=null;}

const tileSizeCycle=['mini','small','medium','wide','tall','large','xl','hero'];
function quickResizeApp(event,id){
  event.stopPropagation();if(!panelEditMode)return;const a=apps.find(x=>x.id===id);if(!a)return;
  const current=tileSizeCycle.indexOf(a.size);const next=tileSizeCycle[(current+1)%tileSizeCycle.length];a.size=next;draftAppChanges.set(id,{size:next});renderApps();
}
async function duplicateApp(event,id){
  event.stopPropagation();
  try{const r=await fetch(`/api/apps/${id}/duplicate`,{method:'POST'});const data=await r.json();if(!r.ok)throw new Error(data.detail||'Не удалось дублировать приложение');await loadData();panelEditMode=true;draftAppOrder=apps.map(a=>a.id);draftCategoryOrder=categories.map(c=>c.id);updatePanelEditControls();renderCategories();renderApps();}
  catch(e){alert(e.message)}
}

function fillCategorySelect(){document.getElementById('categoryId').innerHTML=categories.map(c=>`<option value="${c.id}">${iconHtml(c.icon,'select-icon')} ${escapeHtml(c.name)}</option>`).join('')}

const appIcons=['🚀','🎬','🎥','💻','🌐','📁','🛠️','⚙️','📊','📈','🎮','🎵','📷','📝','📚','🔧','🧰','🗂️','⭐','❤️','🔥','💡','🔐','🖥️','📦','🐳','🧪','🛰️','🗃️','🖱️','⌨️','🧩','🛒','☁️','📌','🔗','📰','🎨','🎧','📱','🖨️','💾','🛍️','🏢','🏡','🚗','✈️','🗺️','💰','📅','✅','❗','❓','🔔'];
const categoryIcons=['📁','🚀','🛠️','📊','💻','🌐','🎮','🎵','🎬','📚','💼','🏠','⭐','🔥','⚙️','🔧','🧰','🗂️','📈','💡','🧪','📌','🔗','📰','🎨','📱','🏢','🏡','🗺️','💰'];

function iconHtml(value, className=''){
  const v=String(value??'').trim();
  if(v.startsWith('/icons/')) return `<img class="${className} icon-image" src="${escapeHtml(v)}" alt="" loading="lazy">`;
  return `<span class="${className}">${escapeHtml(v||'—')}</span>`;
}

function renderIconChoices(containerId,inputId,icons){
  const el=document.getElementById(containerId);
  if(!el)return;
  el.innerHTML=icons.map(icon=>`<button type="button" class="icon-choice" data-icon="${escapeHtml(icon)}" title="Выбрать ${escapeHtml(icon)}" onclick="setIcon('${inputId}','${containerId}','${icon}')">${icon}</button>`).join('');
  syncIconPicker(inputId,containerId);
}

function setIcon(inputId,containerId,icon){
  const input=document.getElementById(inputId);
  if(!input)return;
  input.value=icon;
  syncIconPicker(inputId,containerId);
  input.focus();
}

function syncIconPicker(inputId,containerId){
  const input=document.getElementById(inputId);
  const container=document.getElementById(containerId);
  if(!input||!container)return;
  const value=input.value.trim();
  container.querySelectorAll('.icon-choice').forEach(btn=>btn.classList.toggle('selected',btn.dataset.icon===value));
  const preview=document.getElementById(inputId==='icon'?'appIconPreview':inputId==='groupIcon'?'groupIconPreview':'categoryIconPreview');
  if(preview)preview.innerHTML=iconHtml(value,'preview-image');
  const state=document.getElementById(inputId==='icon'?'appIconSourceStatus':inputId==='groupIcon'?'groupIconSourceStatus':'categoryIconSourceStatus');
  if(state)state.textContent=value.startsWith('/icons/')?'Локальная иконка сохранена':(value?'Emoji / текстовый значок':'Иконка не выбрана');
}

function clearIcon(inputId,containerId){
  const input=document.getElementById(inputId);
  if(!input)return;
  input.value='';
  syncIconPicker(inputId,containerId);
  input.focus();
}

async function uploadIconFile(inputId,containerId,statusId,event){
  const file=event.target.files?.[0];
  event.target.value='';
  if(!file)return;
  const status=document.getElementById(statusId);
  if(status)status.textContent='Загрузка...';
  try{
    const form=new FormData();
    form.append('file',file);
    const r=await fetch('/api/icons/upload',{method:'POST',body:form});
    const data=await r.json();
    if(!r.ok)throw new Error(data.detail||'Не удалось загрузить иконку');
    document.getElementById(inputId).value=data.icon;
    syncIconPicker(inputId,containerId);
  }catch(e){
    if(status)status.textContent='Ошибка загрузки';
    alert(e.message);
  }
}

async function importIconFromUrl(inputId,containerId,urlInputId,statusId){
  const url=document.getElementById(urlInputId)?.value.trim();
  const status=document.getElementById(statusId);
  if(!url){alert('Укажите URL изображения');return}
  if(status)status.textContent='Скачивание...';
  try{
    const r=await fetch('/api/icons/from-url',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url})});
    const data=await r.json();
    if(!r.ok)throw new Error(data.detail||'Не удалось скачать иконку');
    document.getElementById(inputId).value=data.icon;
    syncIconPicker(inputId,containerId);
    document.getElementById(urlInputId).value='';
  }catch(e){
    if(status)status.textContent='Ошибка загрузки';
    alert(e.message);
  }
}

async function findFavicon(inputId,containerId,siteUrlInputId,statusId){
  const url=document.getElementById(siteUrlInputId)?.value.trim();
  const status=document.getElementById(statusId);
  if(!url){alert('Сначала укажите URL приложения');return}
  if(status)status.textContent='Поиск favicon...';
  try{
    const r=await fetch('/api/icons/favicon',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url})});
    const data=await r.json();
    if(!r.ok)throw new Error(data.detail||'Favicon не найден');
    document.getElementById(inputId).value=data.icon;
    syncIconPicker(inputId,containerId);
  }catch(e){
    if(status)status.textContent='Favicon не найден';
    alert(e.message);
  }
}

function updateTileSizePreview(){
  const value=document.getElementById('tileSize')?.value||'medium';
  document.querySelectorAll('.tile-size-demo').forEach(el=>el.classList.remove('active'));
  const selected=document.querySelector(`.tile-size-demo-${value}`);
  if(selected)selected.classList.add('active');
}

function getTileAppearanceFromForm(){
  const mode=document.getElementById('tileBgMode')?.value||'default';
  let value='';
  if(mode==='color') value=document.getElementById('tileBgColor')?.value||'#191d27';
  if(mode==='image') value=document.getElementById('tileBgImage')?.value.trim()||'';
  return {
    tile_bg_mode:mode,
    tile_bg_value:value,
    tile_bg_scale:Math.round(clampNumber(document.getElementById('tileBgScale')?.value,50,200,100)),
    tile_opacity:clampNumber(document.getElementById('tileOpacity')?.value,45,100,90)/100,
    tile_blur:clampNumber(document.getElementById('tileBlur')?.value,0,20,6),
    tile_icon_size:Math.round(clampNumber(document.getElementById('tileIconSize')?.value,24,96,48)),
    tile_title_size:Math.round(clampNumber(document.getElementById('tileTitleSize')?.value,12,28,17)),
    tile_title_color:document.getElementById('tileTitleColor')?.value||'#ffffff',
    tile_description_color:document.getElementById('tileDescriptionColor')?.value||'#cbd5e1',
    tile_url_color:document.getElementById('tileUrlColor')?.value||'#94a3b8',
    tile_show_description:!!document.getElementById('tileShowDescription')?.checked,
    tile_show_url:!!document.getElementById('tileShowUrl')?.checked
  };
}

function setTileAppearanceForm(a={}){
  const mode=['default','color','image'].includes(a.tile_bg_mode)?a.tile_bg_mode:'default';
  const bgValue=String(a.tile_bg_value||'');
  const modeEl=document.getElementById('tileBgMode'); if(modeEl)modeEl.value=mode;
  const colorEl=document.getElementById('tileBgColor'); if(colorEl)colorEl.value=/^#[0-9a-f]{6}$/i.test(bgValue)?bgValue:'#191d27';
  const imageEl=document.getElementById('tileBgImage'); if(imageEl)imageEl.value=mode==='image'?bgValue:'';
  const setRange=(id,value)=>{const el=document.getElementById(id);if(el)el.value=String(value);};
  setRange('tileBgScale',Math.round(clampNumber(a.tile_bg_scale,50,200,100)));
  setRange('tileOpacity',Math.round(clampNumber(a.tile_opacity,0.45,1,0.90)*100));
  setRange('tileBlur',clampNumber(a.tile_blur,0,20,6));
  setRange('tileIconSize',Math.round(clampNumber(a.tile_icon_size,24,96,48)));
  setRange('tileTitleSize',Math.round(clampNumber(a.tile_title_size,12,28,17)));
  const setColor=(id,value,def)=>{const el=document.getElementById(id);if(el)el.value=/^#[0-9a-f]{6}$/i.test(String(value||''))?String(value):def;};
  setColor('tileTitleColor',a.tile_title_color,'#ffffff');
  setColor('tileDescriptionColor',a.tile_description_color,'#cbd5e1');
  setColor('tileUrlColor',a.tile_url_color,'#94a3b8');
  const desc=document.getElementById('tileShowDescription');if(desc)desc.checked=!(a.tile_show_description===false||a.tile_show_description===0||a.tile_show_description==="0");
  const showUrl=document.getElementById('tileShowUrl');if(showUrl)showUrl.checked=!!a.tile_show_url;
  updateTileAppearancePreview();
}

function applyLiveTileAppearancePreview(){
  const appId=Number(document.getElementById('appId')?.value||0);
  if(!appId)return;
  const card=document.querySelector(`.app-card[data-app-id="${appId}"]`);
  if(!card)return;

  const appearance=getTileAppearanceFromForm();
  const opacity=appearance.tile_opacity;
  const bgScale=appearance.tile_bg_scale;
  const blur=appearance.tile_blur;
  const iconSize=appearance.tile_icon_size;
  const titleSize=appearance.tile_title_size;
  const titleColor=appearance.tile_title_color||'#ffffff';
  const descriptionColor=appearance.tile_description_color||'#cbd5e1';
  const urlColor=appearance.tile_url_color||'#94a3b8';
  const mode=appearance.tile_bg_mode;
  const value=appearance.tile_bg_value;
  const rgb=getComputedStyle(document.documentElement).getPropertyValue('--card-rgb').trim()||'25,29,39';

  card.style.setProperty('--tile-bg-scale',String(bgScale/100));
  const bgLayer=card.querySelector(':scope > .tile-background-layer');
  if(bgLayer){ bgLayer.style.width=`${bgScale}%`; bgLayer.style.height=`${bgScale}%`; }
  card.style.setProperty('--tile-blur',`${blur}px`);
  card.style.setProperty('--tile-icon-size',`${iconSize}px`);
  card.style.setProperty('--tile-title-size',`${titleSize}px`);
  card.style.setProperty('--tile-title-color',safeCssColor(titleColor));
  card.style.setProperty('--tile-description-color',safeCssColor(descriptionColor));
  card.style.setProperty('--tile-url-color',safeCssColor(urlColor));

  if(mode==='image' && value){
    card.classList.add('tile-image-background');
    card.style.setProperty('--tile-bg-image',`url("${safeCssUrl(value)}")`);
    card.style.setProperty('--tile-bg-opacity',String(opacity));
    card.style.backgroundColor=`rgba(${rgb},1)`;
  }else{
    card.classList.remove('tile-image-background');
    card.style.setProperty('--tile-bg-image','none');
    card.style.setProperty('--tile-bg-opacity','1');
    if(mode==='color'){
      const colorRgb=hexToRgb(value)||rgb;
      card.style.backgroundColor=`rgba(${colorRgb},${opacity})`;
    }else{
      card.style.backgroundColor=`rgba(${rgb},${opacity})`;
    }
  }

  const icon=card.querySelector(':scope > .icon');
  const title=card.querySelector(':scope > .app-name');
  if(icon){
    icon.style.width=`${iconSize}px`;
    icon.style.height=`${iconSize}px`;
    icon.style.fontSize=`${Math.max(18,Math.round(iconSize*.52))}px`;
  }
  if(title)title.style.fontSize=`${titleSize}px`;
}

function updateTileAppearancePreview(){
  const mode=document.getElementById('tileBgMode')?.value||'default';
  document.getElementById('tileBgColorRow')?.classList.toggle('hidden',mode!=='color');
  document.getElementById('tileBgImageRow')?.classList.toggle('hidden',mode!=='image');
  document.getElementById('tileBgScaleRow')?.classList.toggle('hidden',mode!=='image');
  const opacity=clampNumber(document.getElementById('tileOpacity')?.value,45,100,90)/100;
  const bgScale=Math.round(clampNumber(document.getElementById('tileBgScale')?.value,50,200,100));
  const blur=clampNumber(document.getElementById('tileBlur')?.value,0,20,6);
  const iconSize=Math.round(clampNumber(document.getElementById('tileIconSize')?.value,24,96,48));
  const titleSize=Math.round(clampNumber(document.getElementById('tileTitleSize')?.value,12,28,17));
  const titleColor=document.getElementById('tileTitleColor')?.value||'#ffffff';
  const descriptionColor=document.getElementById('tileDescriptionColor')?.value||'#cbd5e1';
  const urlColor=document.getElementById('tileUrlColor')?.value||'#94a3b8';
  const color=document.getElementById('tileBgColor')?.value||'#191d27';
  const image=document.getElementById('tileBgImage')?.value.trim()||'';
  const preview=document.getElementById('tileStylePreview');
  if(preview){
    const rgb=mode==='color'?(hexToRgb(color)||'25,29,39'):(getComputedStyle(document.documentElement).getPropertyValue('--card-rgb').trim()||'25,29,39');
    preview.style.backgroundColor=`rgba(${rgb},${mode==='image'?1:opacity})`;
    preview.style.backdropFilter=`blur(${blur}px)`;
    preview.style.webkitBackdropFilter=`blur(${blur}px)`;
    preview.style.setProperty('--preview-bg-size',`${bgScale}%`);
    preview.style.setProperty('--preview-tile-blur',`${blur}px`);
    preview.style.setProperty('--preview-title-color',safeCssColor(titleColor));
    preview.style.setProperty('--preview-description-color',safeCssColor(descriptionColor));
    preview.style.setProperty('--preview-url-color',safeCssColor(urlColor));
    preview.style.setProperty('--preview-image-opacity',String(opacity));
    preview.style.setProperty('--preview-image', (mode==='image'&&image) ? `url("${safeCssUrl(image)}")` : 'none');
    preview.style.backgroundImage='none';
    preview.classList.toggle('preview-has-image',mode==='image'&&!!image);
    const icon=preview.querySelector('.preview-icon'); if(icon){icon.style.width=`${iconSize}px`;icon.style.height=`${iconSize}px`;icon.style.fontSize=`${Math.max(18,Math.round(iconSize*.52))}px`;}
    const title=preview.querySelector('.preview-title'); if(title)title.style.fontSize=`${titleSize}px`;
    const desc=preview.querySelector('.preview-description'); if(desc){desc.classList.toggle('hidden',!document.getElementById('tileShowDescription')?.checked); desc.textContent=document.getElementById('description')?.value.trim()||'Краткое описание приложения';}
    const url=preview.querySelector('.preview-url'); if(url){url.classList.toggle('hidden',!document.getElementById('tileShowUrl')?.checked); url.textContent=document.getElementById('url')?.value.trim()||'https://example.com';}
  }
  const valueEls={tileBgScaleValue:`${bgScale}%`,tileOpacityValue:`${Math.round(opacity*100)}%`,tileBlurValue:`${blur} px`,tileIconSizeValue:`${iconSize} px`,tileTitleSizeValue:`${titleSize} px`};
  for(const [id,value] of Object.entries(valueEls)){const el=document.getElementById(id);if(el)el.textContent=value;}
  applyLiveTileAppearancePreview();
}

async function persistTileAppearanceForExistingApp(){
  const id=Number(document.getElementById('appId')?.value||0);
  if(!id)return;
  const a=apps.find(x=>x.id===id);
  if(!a)return;
  const item={
    name:document.getElementById('name').value.trim(),
    url:document.getElementById('url').value.trim(),
    description:document.getElementById('description').value.trim(),
    category_id:Number(document.getElementById('categoryId').value),
    group_id:(document.getElementById('groupId')?.value||'') ? Number(document.getElementById('groupId').value) : null,
    icon:document.getElementById('icon').value.trim()||'🚀',
    favorite:document.getElementById('favorite').checked,
    open_mode:document.getElementById('openMode').value==='embedded'?'embedded':'external',
    size:document.getElementById('tileSize').value,
    ...getTileAppearanceFromForm()
  };
  const r=await fetch(`/api/apps/${id}`,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(item)});
  if(!r.ok){const data=await r.json().catch(()=>({}));throw new Error(data.detail||'Не удалось сохранить фон плитки');}
  const updated=await r.json();
  apps=apps.map(x=>x.id===id ? {...x,...updated} : x);
  renderApps();
}

async function uploadTileBackgroundFile(event){
  const file=event.target.files?.[0];event.target.value='';if(!file)return;
  try{
    const form=new FormData();form.append('file',file);
    const r=await fetch('/api/tile-background/upload',{method:'POST',body:form});
    const data=await r.json();if(!r.ok)throw new Error(data.detail||'Не удалось загрузить изображение');
    const mode=document.getElementById('tileBgMode');if(mode)mode.value='image';
    const input=document.getElementById('tileBgImage');if(input)input.value=data.url||'';
    updateTileAppearancePreview();
    await persistTileAppearanceForExistingApp();
  }catch(e){alert(e.message)}
}

async function importTileBackgroundFromUrl(){
  const input=document.getElementById('tileBgImage');const url=input?.value.trim();
  if(!url){alert('Укажите URL изображения');return}
  try{
    let data;
    if(url.startsWith('/backgrounds/')){
      data={url};
    }else{
      const r=await fetch('/api/tile-background/from-url',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url})});
      data=await r.json();if(!r.ok)throw new Error(data.detail||'Не удалось скачать изображение');
    }
    input.value=data.url||url;
    const mode=document.getElementById('tileBgMode');if(mode)mode.value='image';
    updateTileAppearancePreview();
    await persistTileAppearanceForExistingApp();
  }catch(e){alert(e.message)}
}

function fillGroupSelect(preferredId=null){
  const select=document.getElementById('groupId');
  if(!select)return;
  const categoryId=Number(document.getElementById('categoryId')?.value||0);
  const current=preferredId!==null&&preferredId!==undefined ? Number(preferredId) : Number(select.value||0);
  const list=groups.filter(g=>g.category_id===categoryId).sort((a,b)=>(a.sort_order-b.sort_order)||(a.id-b.id));
  select.innerHTML=`<option value="">Без группы</option>`+list.map(g=>`<option value="${g.id}">${iconHtml(g.icon,'select-icon')} ${escapeHtml(g.name)}</option>`).join('');
  if(list.some(g=>g.id===current))select.value=String(current);else select.value='';
}

function openGroupManager(){
  if(typeof selectedCategory!=='number'){alert('Сначала выберите категорию');return}
  const modal=document.getElementById('groupManagerModal');
  if(!modal)return;
  modal.classList.remove('hidden');
  renderGroupManager();
}

function closeGroupManager(){document.getElementById('groupManagerModal')?.classList.add('hidden')}

function renderGroupManager(){
  const list=document.getElementById('groupManagerList');
  const label=document.getElementById('groupManagerCategory');
  if(typeof selectedCategory!=='number'){
    if(label)label.textContent='Выберите категорию на главной странице.';
    if(list)list.innerHTML='';
    return;
  }
  const category=categories.find(c=>c.id===selectedCategory);
  const visible=groups.filter(g=>g.category_id===selectedCategory).sort((a,b)=>(a.sort_order-b.sort_order)||(a.id-b.id));
  if(label)label.textContent=`Категория: ${category?.name||''}`;
  if(!list)return;
  if(!visible.length){
    list.innerHTML='<div class="group-manager-empty">В этой категории пока нет групп.</div>';
    return;
  }
  list.innerHTML=visible.map(g=>{
    const count=apps.filter(a=>a.group_id===g.id).length;
    const active=selectedGroup===g.id?' active':'';
    return `<div class="group-manager-item${active}">
      <button type="button" class="group-manager-select" onclick="selectGroupFromManager(${g.id})">${iconHtml(g.icon,'group-icon')}<span>${escapeHtml(g.name)}</span><span class="count">${count}</span></button>
      <div class="group-manager-item-actions">
        <button type="button" title="Изменить" onclick="editGroupFromManager(${g.id})">✎</button>
        <button type="button" title="Удалить" onclick="deleteGroupFromManager(${g.id})">🗑</button>
      </div>
    </div>`;
  }).join('');
}

function selectGroupFromManager(id){
  selectGroup(id);
  renderGroupManager();
}

function editGroupFromManager(id){
  const g=groups.find(x=>x.id===id);
  if(g)openGroupModal(g);
}

async function deleteGroupFromManager(id){
  const g=groups.find(x=>x.id===id);
  if(!g||!confirm(`Удалить группу «${g.name}»? Приложения останутся в категории без группы.`))return;
  const r=await fetch(`/api/groups/${g.id}`,{method:'DELETE'});
  if(!r.ok){alert((await r.json()).detail||'Ошибка удаления группы');return}
  if(selectedGroup===g.id)selectedGroup='all';
  await loadData();
  if(document.getElementById('groupManagerModal') && !document.getElementById('groupManagerModal').classList.contains('hidden'))renderGroupManager();
}

function openGroupModal(g=null){
  if(typeof selectedCategory!=='number'){alert('Сначала выберите категорию');return}
  document.getElementById('groupModal').classList.remove('hidden');
  document.getElementById('groupModalTitle').textContent=g?'Изменить группу':'Создать группу';
  document.getElementById('groupEditId').value=g?.id||'';
  document.getElementById('groupCategoryId').value=selectedCategory;
  document.getElementById('groupName').value=g?.name||'';
  document.getElementById('groupIcon').value=g?.icon||'📂';
  document.getElementById('groupIconUrl').value='';
  renderIconChoices('groupIconChoices','groupIcon',categoryIcons);
}
function closeGroupModal(){document.getElementById('groupModal')?.classList.add('hidden')}
async function saveGroup(e){
  e.preventDefault();
  const id=document.getElementById('groupEditId').value;
  const item={category_id:Number(document.getElementById('groupCategoryId').value),name:document.getElementById('groupName').value.trim(),icon:document.getElementById('groupIcon').value.trim()||'📂'};
  const r=await fetch(id?`/api/groups/${id}`:'/api/groups',{method:id?'PUT':'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(item)});
  if(!r.ok){alert((await r.json()).detail||'Ошибка сохранения группы');return}
  closeGroupModal();
  await loadData();
  renderGroupBar();
  renderApps();
  if(document.getElementById('groupManagerModal') && !document.getElementById('groupManagerModal').classList.contains('hidden')) renderGroupManager();
}
function editSelectedGroup(){if(typeof selectedCategory!=='number'||selectedGroup==='all'){alert('Сначала выберите группу');return}const g=groups.find(x=>x.id===selectedGroup);if(g)openGroupModal(g)}
async function deleteSelectedGroup(){if(typeof selectedCategory!=='number'||selectedGroup==='all'){alert('Сначала выберите группу');return}const g=groups.find(x=>x.id===selectedGroup);if(!g||!confirm(`Удалить группу «${g.name}»? Приложения останутся в категории без группы.`))return;const r=await fetch(`/api/groups/${g.id}`,{method:'DELETE'});if(!r.ok){alert((await r.json()).detail||'Ошибка удаления группы');return}selectedGroup='all';await loadData();}

const LOCAL_SERVICE_TEMPLATES = [
  // Музыка и медиасерверы
  {id:'mstream',name:'mStream Music',description:'Музыкальный сервер и веб-плеер',icon:'🎵',port:3000,categoryHint:'Музыка',open_mode:'embedded'},
  {id:'navidrome',name:'Navidrome',description:'Лёгкий музыкальный сервер',icon:'🎶',port:4533,categoryHint:'Музыка',open_mode:'external'},
  {id:'emby',name:'Emby',description:'Медиасервер и библиотека фильмов',icon:'📺',port:8096,categoryHint:'Медиа',open_mode:'external'},
  {id:'jellyfin',name:'Jellyfin',description:'Свободный медиасервер',icon:'🎬',port:8096,categoryHint:'Медиа',open_mode:'external'},
  {id:'plex',name:'Plex',description:'Медиатека и потоковое воспроизведение',icon:'🎞️',port:32400,categoryHint:'Медиа',open_mode:'external'},
  {id:'tautulli',name:'Tautulli',description:'Статистика и мониторинг Plex',icon:'📈',port:8181,categoryHint:'Медиа',open_mode:'external'},
  {id:'audiobookshelf',name:'Audiobookshelf',description:'Аудиокниги и подкасты',icon:'🎧',port:13378,categoryHint:'Медиа',open_mode:'external'},
  {id:'immich',name:'Immich',description:'Управление фото и видео',icon:'🖼️',port:2283,categoryHint:'Медиа',open_mode:'external'},
  // Торрент-клиенты и загрузки
  {id:'qbittorrent',name:'qBittorrent',description:'Торрент-клиент с веб-интерфейсом',icon:'🌊',port:8080,categoryHint:'Загрузки',open_mode:'external'},
  {id:'transmission',name:'Transmission',description:'Лёгкий торрент-клиент',icon:'⬇️',port:9091,categoryHint:'Загрузки',open_mode:'external'},
  {id:'deluge',name:'Deluge',description:'Торрент-клиент и веб-панель',icon:'🧲',port:8112,categoryHint:'Загрузки',open_mode:'external'},
  {id:'rutorrent',name:'ruTorrent',description:'Веб-интерфейс для rTorrent',icon:'🌀',port:8080,categoryHint:'Загрузки',open_mode:'external'},
  {id:'sabnzbd',name:'SABnzbd',description:'Загрузчик Usenet',icon:'📥',port:8080,categoryHint:'Загрузки',open_mode:'external'},
  {id:'nzbget',name:'NZBGet',description:'Загрузчик NZB/Usenet',icon:'📦',port:6789,categoryHint:'Загрузки',open_mode:'external'},
  // Автоматизация медиатеки
  {id:'sonarr',name:'Sonarr',description:'Управление библиотекой сериалов',icon:'📺',port:8989,categoryHint:'Медиа',open_mode:'external'},
  {id:'radarr',name:'Radarr',description:'Управление библиотекой фильмов',icon:'🎬',port:7878,categoryHint:'Медиа',open_mode:'external'},
  {id:'lidarr',name:'Lidarr',description:'Управление музыкальной библиотекой',icon:'🎧',port:8686,categoryHint:'Музыка',open_mode:'external'},
  {id:'readarr',name:'Readarr',description:'Управление книгами и аудиокнигами',icon:'📚',port:8787,categoryHint:'Медиа',open_mode:'external'},
  {id:'bazarr',name:'Bazarr',description:'Поиск и управление субтитрами',icon:'💬',port:6767,categoryHint:'Медиа',open_mode:'external'},
  {id:'prowlarr',name:'Prowlarr',description:'Менеджер индексаторов',icon:'🧰',port:9696,categoryHint:'Сервер',open_mode:'external'},
  {id:'jellyseerr',name:'Jellyseerr',description:'Запросы на фильмы и сериалы',icon:'🎟️',port:5055,categoryHint:'Медиа',open_mode:'external'},
  {id:'overseerr',name:'Overseerr',description:'Запросы на фильмы и сериалы для Plex',icon:'🎫',port:5055,categoryHint:'Медиа',open_mode:'external'},
  // Файлы, синхронизация и облако
  {id:'nextcloud',name:'Nextcloud',description:'Личное облако и совместная работа',icon:'☁️',port:8080,categoryHint:'Файлы',open_mode:'external'},
  {id:'syncthing',name:'Syncthing',description:'Синхронизация файлов между устройствами',icon:'🔄',port:8384,categoryHint:'Файлы',open_mode:'external'},
  {id:'filebrowser',name:'File Browser',description:'Веб-управление файлами',icon:'📁',port:8080,categoryHint:'Файлы',open_mode:'external'},
  // Сервер и сеть
  {id:'portainer',name:'Portainer',description:'Управление Docker-контейнерами',icon:'🐳',port:9000,categoryHint:'Сервер',open_mode:'external'},
  {id:'dockge',name:'Dockge',description:'Управление Docker Compose проектами',icon:'🐋',port:5001,categoryHint:'Сервер',open_mode:'external'},
  {id:'proxmox',name:'Proxmox VE',description:'Управление виртуальными машинами и контейнерами',icon:'🖥️',port:8006,categoryHint:'Сервер',open_mode:'external'},
  {id:'openmediavault',name:'OpenMediaVault',description:'Управление NAS и хранилищем',icon:'💽',port:80,categoryHint:'Сервер',open_mode:'external'},
  {id:'nginx-proxy-manager',name:'Nginx Proxy Manager',description:'Управление reverse proxy и SSL',icon:'🌐',port:81,categoryHint:'Сеть',open_mode:'external'},
  {id:'adguard',name:'AdGuard Home',description:'DNS-фильтрация рекламы и трекеров',icon:'🛡️',port:3000,categoryHint:'Сеть',open_mode:'external'},
  {id:'pihole',name:'Pi-hole',description:'Сетевой DNS-блокировщик рекламы',icon:'🕳️',port:80,categoryHint:'Сеть',open_mode:'external'},
  {id:'uptime-kuma',name:'Uptime Kuma',description:'Мониторинг доступности сервисов',icon:'💚',port:3001,categoryHint:'Сервер',open_mode:'external'},
  {id:'grafana',name:'Grafana',description:'Панели мониторинга и метрики',icon:'📊',port:3000,categoryHint:'Сервер',open_mode:'external'},
  {id:'prometheus',name:'Prometheus',description:'Сбор и хранение метрик',icon:'📈',port:9090,categoryHint:'Сервер',open_mode:'external'},
  {id:'homeassistant',name:'Home Assistant',description:'Управление умным домом',icon:'🏠',port:8123,categoryHint:'Дом',open_mode:'external'}
];

function openServiceTemplatesModal(){
  const modal=document.getElementById('serviceTemplatesModal');
  const grid=document.getElementById('serviceTemplateGrid');
  if(!modal||!grid)return;
  grid.innerHTML=LOCAL_SERVICE_TEMPLATES.map(t=>`<button type="button" class="service-template-card" onclick="selectLocalServiceTemplate('${t.id}')"><span class="service-template-icon">${escapeHtml(t.icon)}</span><span class="service-template-copy"><strong>${escapeHtml(t.name)}</strong><small>${escapeHtml(t.description)}</small><code>:${t.port}</code></span><span class="service-template-add">＋</span></button>`).join('');
  modal.classList.remove('hidden');
}
function closeServiceTemplatesModal(){document.getElementById('serviceTemplatesModal')?.classList.add('hidden')}
function selectLocalServiceTemplate(templateId){
  const t=LOCAL_SERVICE_TEMPLATES.find(item=>item.id===templateId);
  if(!t)return;
  closeServiceTemplatesModal();
  const categoryName=String(t.categoryHint||'').toLowerCase();
  const preferred=categories.find(c=>String(c.name||'').toLowerCase().includes(categoryName));
  const categoryId=preferred?.id ?? (typeof selectedCategory==='number'?selectedCategory:categories[0]?.id);
  openAppModal({name:t.name,url:`http://192.168.1.100:${t.port}`,description:t.description,icon:t.icon,favorite:false,open_mode:t.open_mode,size:'medium',category_id:categoryId,group_id:null,tile_bg_mode:'default',tile_bg_value:'',tile_bg_scale:100,tile_opacity:.90,tile_blur:6,tile_icon_size:48,tile_title_size:17,tile_title_color:'#ffffff',tile_description_color:'#cbd5e1',tile_url_color:'#94a3b8',tile_show_description:true,tile_show_url:false});
  const url=document.getElementById('url');
  if(url){url.focus();url.select()}
}

function openAppModal(a=null){
  document.getElementById('modal').classList.remove('hidden');
  document.getElementById('modalTitle').textContent=a?'Изменить приложение':'Добавить приложение';
  document.getElementById('appId').value=a?.id||'';
  document.getElementById('name').value=a?.name||'';
  document.getElementById('url').value=a?.url||'';
  document.getElementById('openMode').value=a?.open_mode==='embedded'?'embedded':'external';
  document.getElementById('description').value=a?.description||'';
  document.getElementById('icon').value=a?.icon||'🚀';
  document.getElementById('appIconUrl').value='';
  renderIconChoices('appIconChoices','icon',appIcons);
  document.getElementById('favorite').checked=!!a?.favorite;
  document.getElementById('tileSize').value=['mini','small','medium','wide','tall','large','xl','hero'].includes(a?.size)?a.size:'medium';
  setTileAppearanceForm(a||{});
  fillCategorySelect();
  if(a)document.getElementById('categoryId').value=a.category_id;
  else if(typeof selectedCategory==='number')document.getElementById('categoryId').value=selectedCategory;
  fillGroupSelect(a?.group_id ?? (typeof selectedCategory==='number' && selectedGroup!=='all' ? selectedGroup : null));
  updateTileSizePreview();
}

function closeModal(){document.getElementById('modal').classList.add('hidden')}
function editApp(id){const a=apps.find(x=>x.id===id);if(a)openAppModal(a)}

async function saveApp(e){
  e.preventDefault();
  const id=document.getElementById('appId').value;
  const item={
    name:document.getElementById('name').value.trim(),
    url:document.getElementById('url').value.trim(),
    description:document.getElementById('description').value.trim(),
    category_id:Number(document.getElementById('categoryId').value),
    group_id:(document.getElementById('groupId')?.value||'') ? Number(document.getElementById('groupId').value) : null,
    icon:document.getElementById('icon').value.trim()||'🚀',
    favorite:document.getElementById('favorite').checked,
    open_mode:document.getElementById('openMode').value==='embedded'?'embedded':'external',
    size:document.getElementById('tileSize').value,
    ...getTileAppearanceFromForm()
  };
  const r=await fetch(id?`/api/apps/${id}`:'/api/apps',{method:id?'PUT':'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(item)});
  if(!r.ok){alert((await r.json()).detail||'Ошибка сохранения');return}
  closeModal();
  await loadData();
}

function openCategoryModal(c=null){
  document.getElementById('categoryModal').classList.remove('hidden');
  document.getElementById('categoryModalTitle').textContent=c?'Изменить категорию':'Создать категорию';
  document.getElementById('categoryEditId').value=c?.id||'';
  document.getElementById('categoryName').value=c?.name||'';
  document.getElementById('categoryIcon').value=c?.icon||'📁';
  document.getElementById('categoryIconUrl').value='';
  renderIconChoices('categoryIconChoices','categoryIcon',categoryIcons);
}

function closeCategoryModal(){document.getElementById('categoryModal').classList.add('hidden')}

async function saveCategory(e){
  e.preventDefault();
  const id=document.getElementById('categoryEditId').value;
  const item={name:document.getElementById('categoryName').value.trim(),icon:document.getElementById('categoryIcon').value.trim()||'📁'};
  const r=await fetch(id?`/api/categories/${id}`:'/api/categories',{method:id?'PUT':'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(item)});
  if(!r.ok){alert((await r.json()).detail||'Ошибка сохранения категории');return}
  closeCategoryModal();
  await loadData();
  if(!id){const c=categories.find(x=>x.name===item.name);if(c)selectCategory(c.id)}
}

function editSelectedCategory(){
  if(typeof selectedCategory!=='number'){alert('Сначала выберите категорию');return}
  const c=categories.find(x=>x.id===selectedCategory);if(c)openCategoryModal(c)
}

async function deleteSelectedCategory(){
  if(typeof selectedCategory!=='number'){alert('Сначала выберите категорию');return}
  const c=categories.find(x=>x.id===selectedCategory);
  if(!c||!confirm(`Удалить категорию «${c.name}»?`))return;
  const r=await fetch(`/api/categories/${c.id}`,{method:'DELETE'});
  if(!r.ok){alert((await r.json()).detail||'Категорию нельзя удалить');return}
  selectedCategory='all';
  await loadData();
}

async function deleteApp(id){
  const a=apps.find(x=>x.id===id);
  if(!a||!confirm(`Удалить «${a.name}»?`))return;
  await fetch(`/api/apps/${id}`,{method:'DELETE'});
  await loadData();
}


let discoveredLocalServices=[];

function renderLocalServices(services){
  const box=document.getElementById('localServicesResults');
  if(!box)return;
  discoveredLocalServices=Array.isArray(services)?services:[];
  if(!discoveredLocalServices.length){
    box.innerHTML='<div class="local-services-empty">Сервисы не найдены на стандартных веб-портах.</div>';
    return;
  }
  box.innerHTML=discoveredLocalServices.map((service,index)=>`
    <div class="local-service-item">
      <div class="local-service-main">
        <span class="local-service-icon">${escapeHtml(service.icon||'🌐')}</span>
        <div>
          <strong>${escapeHtml(service.name||'Локальный сервис')}</strong>
          <span>${escapeHtml(service.url||'')} · порт ${Number(service.port)||''}</span>
          ${service.description?`<small>${escapeHtml(service.description)}</small>`:''}
        </div>
      </div>
      <button type="button" onclick="addDiscoveredLocalService(${index})">＋ Добавить</button>
    </div>`).join('');
}

function guessLocalDiscoveryNetwork(){
  const field=document.getElementById('localServicesNetwork');
  if(!field||field.value.trim())return;
  const host=window.location.hostname;
  const m=host.match(/^(\d+)\.(\d+)\.(\d+)\.(\d+)$/);
  if(!m)return;
  const nums=m.slice(1).map(Number);
  if(nums.some((n)=>n<0||n>255))return;
  if((nums[0]===10)||(nums[0]===192&&nums[1]===168)||(nums[0]===172&&nums[1]>=16&&nums[1]<=31))
    field.value=`${nums[0]}.${nums[1]}.${nums[2]}.0/24`;
}

async function discoverLocalServices(){
  const box=document.getElementById('localServicesResults');
  const status=document.getElementById('localServicesStatus');
  const button=document.getElementById('discoverLocalServicesButton');
  const network=(document.getElementById('localServicesNetwork')?.value||'').trim();
  if(!network){guessLocalDiscoveryNetwork();}
  const target=(document.getElementById('localServicesNetwork')?.value||'').trim();
  if(!target){if(status)status.textContent='Укажите приватную IPv4-сеть, например 192.168.1.0/24.';return}
  if(button)button.disabled=true;
  if(status)status.textContent=`Сканируем ${target}…`;
  if(box)box.innerHTML='<div class="local-services-empty">Проверяем адреса и распространённые веб-порты…</div>';
  try{
    const r=await fetch('/api/local-services/discover?network='+encodeURIComponent(target),{cache:'no-store'});
    const data=await r.json();
    if(!r.ok)throw new Error(data.detail||'Не удалось выполнить поиск');
    renderLocalServices(data.services);
    if(status)status.textContent=`Найдено: ${Number(data.count)||0}. Проверено адресов: ${Number(data.hosts_scanned)||0}, портов: ${Number(data.ports_scanned)||0}. Время: ${Number(data.duration_ms)||0} мс.`;
  }catch(e){
    if(box)box.innerHTML='<div class="local-services-empty">Ошибка поиска локальных сервисов.</div>';
    if(status)status.textContent=e.message;
  }finally{if(button)button.disabled=false}
}

function addDiscoveredLocalService(index){
  const service=discoveredLocalServices[index];
  if(!service)return;
  openAppModal({
    name:service.name||'Локальный сервис',
    url:service.url||'',
    description:service.description||`Локальный сервис, порт ${service.port}`,
    icon:service.icon||'🌐',
    favorite:false,
    open_mode:'external',
    size:'medium',
    tile_bg_mode:'default',tile_bg_value:'',tile_bg_scale:100,tile_opacity:.90,tile_blur:6,
    tile_icon_size:48,tile_title_size:17,tile_title_color:'#ffffff',tile_description_color:'#cbd5e1',tile_url_color:'#94a3b8',
    tile_show_description:true,tile_show_url:false
  });
}

function populateFixedCategorySelect(){
  const select=document.getElementById('fixedCategory');
  if(!select)return;
  const options=[
    '<option value="">Не фиксировать</option>',
    '<option value="all">🏠 Все приложения</option>',
    '<option value="favorites">⭐ Избранное</option>',
    ...categories.map(c=>`<option value="${c.id}">${iconHtml(c.icon,'select-icon')} ${escapeHtml(c.name)}</option>`)
  ];
  select.innerHTML=options.join('');
  select.value=fixedCategory;
}

async function saveFixedCategory(){
  const select=document.getElementById('fixedCategory');
  const value=String(select?.value||'');
  try{
    const r=await fetch('/api/preferences',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({theme:currentTheme,fixed_category:value})});
    const data=await r.json();
    if(!r.ok)throw new Error(data.detail||'Не удалось сохранить группу');
    fixedCategory=String(data.fixed_category||'');
    if(fixedCategory==='all') selectedCategory='all';
    else if(fixedCategory==='favorites') selectedCategory='favorites';
    else if(/^\d+$/.test(fixedCategory)) selectedCategory=Number(fixedCategory);
    renderCategories();renderApps();
    const hint=document.getElementById('fixedCategoryHint');
    if(hint)hint.textContent=fixedCategory?'При открытии Dashboard будет автоматически показана выбранная группа.':'Автоматическая фиксация отключена.';
  }catch(e){alert(e.message)}
}

function switchSettingsGroup(group){
  const allowed=['general','appearance','data','integrations','network'];
  const active=allowed.includes(group)?group:'general';
  localStorage.setItem('mdkdv-settings-group',active);
  document.querySelectorAll('[data-settings-group]').forEach(btn=>btn.classList.toggle('active',btn.dataset.settingsGroup===active));
  document.querySelectorAll('[data-settings-panel]').forEach(panel=>panel.classList.toggle('active',panel.dataset.settingsPanel===active));
  if(active==='data') loadBackupList();
}

function restoreSettingsGroup(){
  switchSettingsGroup(localStorage.getItem('mdkdv-settings-group')||'general');
}

function openSettingsModal(){const modal=document.getElementById('settingsModal');if(modal)modal.classList.remove('hidden');restoreSettingsGroup();applyTheme(currentTheme,false);populateFixedCategorySelect();const hint=document.getElementById('fixedCategoryHint');if(hint)hint.textContent=fixedCategory?'При открытии Dashboard будет автоматически показана выбранная группа.':'Автоматическая фиксация отключена.';syncAppearanceControls();loadEmbyConfig();loadBackgroundConfig();loadAppearanceConfig();guessLocalDiscoveryNetwork()}
function closeSettingsModal(){const modal=document.getElementById('settingsModal');if(modal)modal.classList.add('hidden');const file=document.getElementById('settingsFile');if(file)file.value=''}

async function exportSettings(){
  const r=await fetch('/api/settings/export?theme='+encodeURIComponent(currentTheme));
  if(!r.ok){alert('Не удалось подготовить настройки');return}
  const data=await r.json();
  const blob=new Blob([JSON.stringify(data,null,2)],{type:'application/json;charset=utf-8'});
  const url=URL.createObjectURL(blob);
  const a=document.createElement('a');
  a.href=url;
  a.download='My-DashboardKDV-settings.json';
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

async function importSettingsFile(event){
  const file=event.target.files?.[0];
  if(!file)return;
  try{
    const text=await file.text();
    const data=JSON.parse(text);
    if(!Array.isArray(data.categories)||!Array.isArray(data.apps))throw new Error('Неверный формат файла');
    if(data.preferences?.theme)applyTheme(data.preferences.theme); else if(data.theme)applyTheme(data.theme);
    if(!confirm('Импортировать настройки? Текущие приложения и категории будут заменены данными из файла.')){event.target.value='';return}
    const r=await fetch('/api/settings/import',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
    const result=await r.json();
    if(!r.ok)throw new Error(result.detail||'Ошибка импорта');
    selectedCategory='all';
    if(data.preferences?.theme==='light'||data.preferences?.theme==='dark'){ currentTheme=data.preferences.theme; localStorage.setItem('mdkdv-theme',currentTheme); applyTheme(currentTheme,false); }
    closeSettingsModal();
    await loadPreferences();
    await loadData();
    await loadBackgroundConfig();
    await loadAppearanceConfig();
    alert(`Настройки импортированы: ${result.categories} категорий, ${result.apps} приложений.`);
  }catch(e){alert(`Не удалось импортировать настройки: ${e.message}`)}finally{event.target.value=''}
}


function openSelectedAppsExportModal(){
  const modal=document.getElementById('selectedAppsExportModal');
  if(!modal)return;
  selectedAppsForExport=new Set();
  const search=document.getElementById('selectedAppsExportSearch');
  if(search)search.value='';
  renderSelectedAppsExportList();
  modal.classList.remove('hidden');
}

function closeSelectedAppsExportModal(){
  document.getElementById('selectedAppsExportModal')?.classList.add('hidden');
}

function selectedAppsExportLabel(app){
  const category=categories.find(item=>item.id===Number(app.category_id));
  const group=groups.find(item=>item.id===Number(app.group_id));
  return [category?.name,group?.name].filter(Boolean).join(' / ');
}

function updateSelectedAppsExportCount(){
  const count=document.getElementById('selectedAppsExportCount');
  const button=document.getElementById('downloadSelectedAppsButton');
  const number=selectedAppsForExport.size;
  if(count)count.textContent=`Выбрано: ${number} из ${apps.length}`;
  if(button)button.disabled=number===0;
}

function renderSelectedAppsExportList(){
  const list=document.getElementById('selectedAppsExportList');
  if(!list)return;
  const query=String(document.getElementById('selectedAppsExportSearch')?.value||'').trim().toLocaleLowerCase();
  const visible=apps.filter(app=>{
    if(!query)return true;
    const haystack=[app.name,app.url,app.description,selectedAppsExportLabel(app)].join(' ').toLocaleLowerCase();
    return haystack.includes(query);
  });
  if(!visible.length){
    list.innerHTML='<div class="local-services-empty">Ничего не найдено.</div>';
  }else{
    list.innerHTML=visible.map(app=>{
      const extra=selectedAppsExportLabel(app);
      const iconValue=String(app.icon||'🚀');
      const iconMarkup=iconValue.startsWith('/icons/')
        ? `<span class="selected-app-export-icon-image">${iconHtml(iconValue,'selected-app-export-image')}</span>`
        : `<span class="selected-app-export-icon">${escapeHtml(/^https?:\/\//i.test(iconValue)?'🔗':iconValue)}</span>`;
      return `<label class="selected-app-export-item"><input type="checkbox" data-app-id="${Number(app.id)}" ${selectedAppsForExport.has(Number(app.id))?'checked':''} onchange="toggleSelectedAppForExport(this.dataset.appId,this.checked)">${iconMarkup}<span class="selected-app-export-copy"><strong>${escapeHtml(app.name)}</strong><small>${escapeHtml(extra||'Без категории')} · ${escapeHtml(app.url)}</small></span></label>`;
    }).join('');
  }
  updateSelectedAppsExportCount();
}

function toggleSelectedAppForExport(id,checked){
  const appId=Number(id);
  if(!Number.isFinite(appId))return;
  if(checked)selectedAppsForExport.add(appId);else selectedAppsForExport.delete(appId);
  updateSelectedAppsExportCount();
}

function selectAllAppsForExport(checked){
  if(checked)selectedAppsForExport=new Set(apps.map(app=>Number(app.id)));
  else selectedAppsForExport.clear();
  renderSelectedAppsExportList();
}

async function exportSelectedApps(){
  const selected=apps.filter(app=>selectedAppsForExport.has(Number(app.id)));
  if(!selected.length){alert('Сначала выбери хотя бы одно приложение.');return}
  const button=document.getElementById('downloadSelectedAppsButton');
  if(button){button.disabled=true;button.textContent='Готовим файл…'}
  try{
    const response=await fetch('/api/settings/export?theme='+encodeURIComponent(currentTheme),{cache:'no-store'});
    const full=await response.json();
    if(!response.ok)throw new Error(full.detail||'Не удалось подготовить экспорт');
    const selectedIds=new Set(selected.map(app=>Number(app.id)));
    const selectedDataApps=(full.apps||[]).filter(app=>selectedIds.has(Number(app.id)));
    const categoryIds=new Set(selectedDataApps.map(app=>Number(app.category_id)));
    const groupIds=new Set(selectedDataApps.filter(app=>app.group_id!==null&&app.group_id!==undefined).map(app=>Number(app.group_id)));
    const selectedCategories=(full.categories||[]).filter(category=>categoryIds.has(Number(category.id)));
    const selectedGroups=(full.groups||[]).filter(group=>groupIds.has(Number(group.id)));
    const referencedAssets=new Set();
    const rememberAsset=value=>{if(typeof value==='string'&&value.startsWith('/'))referencedAssets.add(value)};
    selectedCategories.forEach(category=>rememberAsset(category.icon));
    selectedGroups.forEach(group=>rememberAsset(group.icon));
    selectedDataApps.forEach(app=>{rememberAsset(app.icon);rememberAsset(app.tile_bg_value)});
    const payload={
      type:'my-dashboardkdv-selected-apps',
      version:1,
      app_name:'My DashboardKDV',
      exported_at:new Date().toISOString(),
      categories:selectedCategories,
      groups:selectedGroups,
      apps:selectedDataApps,
      assets:(full.assets||[]).filter(asset=>referencedAssets.has(asset.path))
    };
    const blob=new Blob([JSON.stringify(payload,null,2)],{type:'application/json;charset=utf-8'});
    const url=URL.createObjectURL(blob);
    const a=document.createElement('a');
    const timestamp=new Date().toISOString().replaceAll(':','-').replaceAll('.','-').slice(0,19);
    a.href=url;
    a.download=`My-DashboardKDV-apps-${timestamp}.json`;
    document.body.appendChild(a);a.click();a.remove();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
    closeSelectedAppsExportModal();
  }catch(error){alert(`Не удалось экспортировать приложения: ${error.message}`)}
  finally{if(button){button.disabled=selectedAppsForExport.size===0;button.textContent='⬇ Скачать JSON'}}
}

async function importSelectedAppsFile(event){
  const file=event.target.files?.[0];
  if(!file)return;
  const status=document.getElementById('selectedAppsImportStatus');
  if(status)status.textContent='Проверяем файл…';
  try{
    const data=JSON.parse(await file.text());
    if(data?.type!=='my-dashboardkdv-selected-apps'||!Array.isArray(data.apps)||!Array.isArray(data.categories)||!Array.isArray(data.groups)){
      throw new Error('Это не файл экспорта выбранных приложений My DashboardKDV. Используй файл, созданный кнопкой «Экспортировать выбранные приложения».');
    }
    if(!data.apps.length)throw new Error('В файле нет приложений.');
    const preview=data.apps.slice(0,5).map(app=>`• ${String(app.name||'Без названия')}`).join('\n');
    const suffix=data.apps.length>5?`\n…и ещё ${data.apps.length-5}`:'';
    if(!confirm(`Добавить из файла ${data.apps.length} приложений?\n\n${preview}${suffix}\n\nТекущие приложения не удаляются. Совпадения по названию и URL будут пропущены.`)){
      if(status)status.textContent='Импорт отменён.';
      return;
    }
    const response=await fetch('/api/apps/import-selected',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
    const result=await response.json();
    if(!response.ok)throw new Error(typeof result.detail==='string'?result.detail:'Сервер не принял файл. Проверь его формат и содержимое.');
    await loadData();
    const summary=`Импорт завершён: добавлено ${result.added||0}, пропущено совпадений ${result.skipped||0}. Создано категорий: ${result.categories_created||0}, групп: ${result.groups_created||0}.`;
    if(status)status.textContent=summary;
    alert(summary);
  }catch(error){
    if(status)status.textContent=`Ошибка импорта: ${error.message}`;
    alert(`Не удалось импортировать приложения: ${error.message}`);
  }finally{
    event.target.value='';
  }
}

function formatBackupBytes(value){
  const bytes=Math.max(0,Number(value)||0);
  if(bytes<1024)return `${bytes} Б`;
  if(bytes<1024*1024)return `${(bytes/1024).toFixed(1)} КБ`;
  if(bytes<1024*1024*1024)return `${(bytes/(1024*1024)).toFixed(1)} МБ`;
  return `${(bytes/(1024*1024*1024)).toFixed(2)} ГБ`;
}

async function loadBackupList(){
  const list=document.getElementById('fullBackupList');
  if(!list)return;
  list.innerHTML='<div class="local-services-empty">Загружаем резервные копии…</div>';
  try{
    const response=await fetch('/api/backups',{cache:'no-store'});
    const data=await response.json();
    if(!response.ok)throw new Error(data.detail||'Не удалось получить список');
    const backups=Array.isArray(data.backups)?data.backups:[];
    if(!backups.length){list.innerHTML='<div class="local-services-empty">Резервных копий пока нет. Нажмите «Создать полную копию».</div>';return;}
    list.innerHTML=backups.map(item=>{
      const date=item.created_at?new Date(item.created_at).toLocaleString():'Дата неизвестна';
      const kind=item.backup_type==='before-restore'?'Перед восстановлением':'Создана вручную';
      const safeName=escapeHtml(item.filename||'backup.zip');
      return `<div class="full-backup-item"><div class="full-backup-info"><strong>🗄 ${safeName}</strong><span>${escapeHtml(date)} · ${formatBackupBytes(item.size_bytes)} · ${kind}</span></div><button type="button" onclick="downloadFullBackup(${JSON.stringify(item.filename)})">⬇ Скачать</button></div>`;
    }).join('');
  }catch(error){
    list.innerHTML=`<div class="local-services-empty">Не удалось загрузить список резервных копий: ${escapeHtml(error.message)}</div>`;
  }
}

function downloadFullBackup(filename){
  const link=document.createElement('a');
  link.href=`/api/backups/${encodeURIComponent(filename)}/download`;
  link.download=filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
}

async function createFullBackup(){
  const button=document.getElementById('createFullBackupButton');
  const status=document.getElementById('backupOperationStatus');
  if(button)button.disabled=true;
  if(status)status.textContent='Создаём согласованную копию базы и файлов…';
  try{
    const response=await fetch('/api/backups',{method:'POST'});
    const result=await response.json();
    if(!response.ok)throw new Error(result.detail||'Ошибка создания резервной копии');
    if(status)status.textContent=`Копия создана: ${result.filename} (${formatBackupBytes(result.size_bytes)}). Сохраняется до пяти последних копий.`;
    await loadBackupList();
    downloadFullBackup(result.filename);
  }catch(error){
    if(status)status.textContent=`Не удалось создать резервную копию: ${error.message}`;
  }finally{
    if(button)button.disabled=false;
  }
}

async function restoreFullBackup(event){
  const input=event.target;
  const file=input.files?.[0];
  const status=document.getElementById('backupOperationStatus');
  if(!file)return;
  if(!file.name.toLowerCase().endsWith('.zip')){
    alert('Выберите ZIP-архив полной резервной копии My DashboardKDV.');
    input.value='';
    return;
  }
  const accepted=confirm('Восстановить Dashboard из ZIP? Все текущие постоянные данные будут заменены содержимым архива. Перед заменой сервер автоматически создаст и сохранит резервную копию текущего состояния. Полный ZIP может содержать API-ключ Emby. Продолжить?');
  if(!accepted){input.value='';return;}
  if(status)status.textContent='Проверяем архив и создаём защитную копию текущих данных…';
  try{
    const form=new FormData();
    form.append('file',file,file.name);
    const response=await fetch('/api/backups/restore',{method:'POST',body:form});
    const result=await response.json();
    if(!response.ok)throw new Error(result.detail||'Не удалось восстановить копию');
    if(status)status.textContent=`Восстановление завершено. Защитная копия текущего состояния: ${result.safety_backup}. Перезагружаем панель…`;
    alert(`Данные восстановлены.\nФайлов: ${result.restored_files}\nЗащитная копия: ${result.safety_backup}\n\nDashboard сейчас перезагрузится.`);
    window.location.reload();
  }catch(error){
    if(status)status.textContent=`Ошибка восстановления: ${error.message}`;
    alert(`Не удалось восстановить резервную копию:\n${error.message}`);
    await loadBackupList();
  }finally{
    input.value='';
  }
}

function escapeHtml(v){return String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'",'&#039;')}
function escapeAttr(v){return escapeHtml(v)}


// DOCKER MONITOR — read-only container overview.
function switchAppView(view){
  const next = ['docker','server','compose'].includes(view) ? view : 'dashboard';
  activeAppView = next;
  document.getElementById('dashboardPage')?.classList.toggle('hidden', next !== 'dashboard');
  document.getElementById('dockerPage')?.classList.toggle('hidden', next !== 'docker');
  document.getElementById('serverPage')?.classList.toggle('hidden', next !== 'server');
  document.getElementById('composePage')?.classList.toggle('hidden', next !== 'compose');
  for(const name of ['Dashboard','Docker','Server','Compose']){
    const key=name.toLowerCase();
    document.getElementById('nav'+name)?.classList.toggle('active', next===key);
    document.getElementById('nav'+name)?.setAttribute('aria-current',next===key?'page':'false');
  }
  if(dockerRefreshTimer){clearInterval(dockerRefreshTimer);dockerRefreshTimer=null;}
  if(serverRefreshTimer){clearInterval(serverRefreshTimer);serverRefreshTimer=null;}
  if(next==='docker'){
    loadDockerContainers();
    dockerRefreshTimer=setInterval(()=>loadDockerContainers(true),15000);
  }else if(next==='server'){
    loadServerMetrics();
    serverRefreshTimer=setInterval(()=>loadServerMetrics(true),30000);
  }else if(next==='compose'){
    loadComposeProjects();
  }
}


function formatDockerUptime(startedAt){
  if(!startedAt || startedAt.startsWith('0001-')) return '—';
  const started=Date.parse(startedAt);
  if(!Number.isFinite(started)) return '—';
  const seconds=Math.max(0,Math.floor((Date.now()-started)/1000));
  const days=Math.floor(seconds/86400);
  const hours=Math.floor((seconds%86400)/3600);
  const minutes=Math.floor((seconds%3600)/60);
  if(days) return days+' дн. '+hours+' ч.';
  if(hours) return hours+' ч. '+minutes+' мин.';
  return minutes+' мин.';
}

function dockerStateLabel(state){
  const labels={running:'Работает',exited:'Остановлен',created:'Создан',restarting:'Перезапуск',paused:'Приостановлен',dead:'Ошибка',removing:'Удаляется'};
  return labels[state]||state||'Неизвестно';
}

function renderDockerMonitor(data){
  const overview=document.getElementById('dockerOverview');
  const list=document.getElementById('dockerContainerList');
  const message=document.getElementById('dockerMessage');
  const updated=document.getElementById('dockerUpdatedAt');
  if(!overview||!list||!message)return;

  if(!data?.configured){
    overview.innerHTML='';
    list.innerHTML='';
    message.innerHTML='<div class="docker-empty"><strong>Docker Monitor не настроен</strong><span>Нужен ограниченный docker-api-proxy и переменная DOCKER_API_URL. Прямой доступ Dashboard к Docker socket не используется.</span></div>';
    return;
  }
  const containers=Array.isArray(data.containers)?data.containers:[];
  const running=Number(data.running)||0;
  const stopped=Number(data.stopped)||0;
  const restarting=Number(data.restarting)||0;
  overview.innerHTML=[
    ['Всего контейнеров',Number(data.total)||containers.length,'total'],
    ['Работают',running,'running'],
    ['Остановлены',stopped,'stopped'],
    ['Перезапускаются',restarting,'restarting']
  ].map(([label,value,kind])=>'<div class="docker-stat '+kind+'"><span>'+label+'</span><strong>'+value+'</strong></div>').join('');
  if(updated) updated.textContent='Обновлено: '+new Date(data.checked_at||Date.now()).toLocaleTimeString('ru-RU')+(data.docker_version?' · Docker '+escapeHtml(data.docker_version):'');
  message.textContent='';
  const query=(document.getElementById('dockerSearch')?.value||'').trim().toLowerCase();
  const filter=document.getElementById('dockerStateFilter')?.value||'all';
  const filtered=containers.filter(item=>{
    const haystack=[item.name,item.image,item.id,item.compose_project,item.compose_service,...(item.names||[])].join(' ').toLowerCase();
    if(query&&!haystack.includes(query))return false;
    if(filter==='running'&&item.state!=='running')return false;
    if(filter==='restarting'&&item.state!=='restarting')return false;
    if(filter==='stopped'&&['running','restarting'].includes(item.state))return false;
    return true;
  });
  if(!filtered.length){
    list.innerHTML='<div class="docker-empty"><strong>Контейнеры не найдены</strong><span>Измени поисковый запрос или фильтр.</span></div>';
    return;
  }
  list.innerHTML=filtered.map(item=>{
    const state=String(item.state||'unknown').toLowerCase();
    const stateClass=['running','restarting'].includes(state)?state:'stopped';
    const ports=(item.ports||[]).map(port=>{
      const target=String(port.PrivatePort||'')+'/'+String(port.Type||'tcp');
      return port.PublicPort?String(port.PublicPort)+' → '+target:target;
    });
    const details=[
      item.image?'<span><b>Образ:</b> '+escapeHtml(item.image)+'</span>':'',
      item.compose_project?'<span><b>Compose project:</b> '+escapeHtml(item.compose_project)+'</span>':'',
      item.compose_service?'<span><b>Compose service:</b> '+escapeHtml(item.compose_service)+'</span>':'',
      ports.length?'<span><b>Порты:</b> '+escapeHtml(ports.join(', '))+'</span>':'',
      item.health?'<span><b>Health:</b> '+escapeHtml(item.health)+'</span>':''
    ].filter(Boolean).join('');
    return '<article class="docker-container-card">'+
      '<div class="docker-container-main"><div class="docker-container-identity"><span class="docker-state-dot '+stateClass+'"></span><div><strong>'+escapeHtml(item.name||item.id)+'</strong><small>'+escapeHtml(item.id||'')+'</small></div></div>'+
      '<span class="docker-state-badge '+stateClass+'">'+escapeHtml(dockerStateLabel(state))+'</span></div>'+
      '<div class="docker-container-meta"><span><b>Образ:</b> '+escapeHtml(item.image||'—')+'</span><span><b>Работает:</b> '+(state==='running'?escapeHtml(formatDockerUptime(item.started_at)):'—')+'</span><span><b>Перезапуски:</b> '+(Number(item.restart_count)||0)+'</span><span><b>Статус:</b> '+escapeHtml(item.status||'—')+'</span></div>'+
      '<div class="docker-container-actions">'+
        (state==='running'?
          '<button type="button" class="docker-action-button" data-docker-action="restart" data-container-id="'+escapeHtml(item.id)+'">↻ Перезапустить</button>'+
          '<button type="button" class="docker-action-button danger" data-docker-action="stop" data-container-id="'+escapeHtml(item.id)+'">■ Остановить</button>':
          (!['restarting','paused','removing'].includes(state)?
            '<button type="button" class="docker-action-button primary" data-docker-action="start" data-container-id="'+escapeHtml(item.id)+'">▶ Запустить</button>':'')
        )+
      '</div>'+
      (details?'<details class="docker-container-details"><summary>Подробнее</summary><div>'+details+'</div></details>':'')+
      '</article>';
  }).join('');
}

async function loadDockerContainers(silent=false){
  if(dockerLoading)return;
  dockerLoading=true;
  const button=document.getElementById('dockerRefreshButton');
  if(button)button.disabled=true;
  try{
    const response=await fetch('/api/docker/containers',{cache:'no-store'});
    const data=await response.json().catch(()=>({}));
    if(!response.ok)throw new Error(data.detail||'Не удалось получить данные Docker');
    dockerContainers=Array.isArray(data.containers)?data.containers:[];
    renderDockerMonitor(data);
  }catch(error){
    const message=document.getElementById('dockerMessage');
    if(message)message.innerHTML='<div class="docker-empty error"><strong>Docker API недоступен</strong><span>'+escapeHtml(error.message)+'</span></div>';
    const list=document.getElementById('dockerContainerList');
    if(list)list.innerHTML='';
    const overview=document.getElementById('dockerOverview');
    if(overview)overview.innerHTML='';
  }finally{
    dockerLoading=false;
    if(button)button.disabled=false;
  }
}

async function runDockerContainerAction(button){
  const action=button.dataset.dockerAction;
  const containerId=button.dataset.containerId;
  const container=dockerContainers.find(item=>item.id===containerId);
  if(!action||!containerId)return;
  const labels={start:'запустить',stop:'остановить',restart:'перезапустить'};
  if(['stop','restart'].includes(action)&&!confirm('Подтвердить: '+labels[action]+' контейнер «'+(container?.name||containerId)+'»?'))return;
  const card=button.closest('.docker-container-card');
  const buttons=card?.querySelectorAll('.docker-action-button')||[];
  buttons.forEach(item=>item.disabled=true);
  button.textContent='Выполняется…';
  try{
    const response=await fetch('/api/docker/containers/'+encodeURIComponent(containerId)+'/'+action,{method:'POST',cache:'no-store'});
    const data=await response.json().catch(()=>({}));
    if(!response.ok)throw new Error(data.detail||data.error||'Не удалось выполнить действие');
    await loadDockerContainers();
  }catch(error){
    alert(error.message);
    buttons.forEach(item=>item.disabled=false);
    button.textContent=action==='start'?'▶ Запустить':action==='stop'?'■ Остановить':'↻ Перезапустить';
  }
}

function refreshDockerFilter(){
  const data={configured:true,containers:dockerContainers,total:dockerContainers.length,
    running:dockerContainers.filter(x=>x.state==='running').length,
    restarting:dockerContainers.filter(x=>x.state==='restarting').length,
    stopped:dockerContainers.filter(x=>!['running','restarting'].includes(x.state)).length};
  renderDockerMonitor(data);
}
// END DOCKER MONITOR

// DOCKER COMPOSE MANAGER — restricted to the single host Compose file.
function composeSetMessage(message,isError=false){
  const node=document.getElementById('composeMessage');
  if(node)node.innerHTML=message?'<div class="docker-empty'+(isError?' error':'')+'">'+escapeHtml(message)+'</div>':'';
}
function composeSetBusy(value){
  composeBusy=!!value;
  for(const id of ['composeReloadButton','composeValidateButton','composeSaveButton','composeApplyButton','composeProjectSelect','composeCreateProjectButton','composeDeleteProjectButton']){
    const button=document.getElementById(id);if(button)button.disabled=composeBusy;
  }
  updateComposeProjectActions();
}
async function composeApi(url,options={}){
  const response=await fetch(url,{cache:'no-store',...options});
  let data={};try{data=await response.json()}catch(e){}
  if(!response.ok)throw new Error(data.detail||'Ошибка запроса к Compose Manager');
  return data;
}
function updateComposeProjectActions(){
  const selected=composeProjects.find(project=>project.id===composeProjectId);
  const button=document.getElementById('composeDeleteProjectButton');
  if(button){
    button.hidden=!selected?.managed;
    button.disabled=composeBusy||!selected?.managed;
  }
  const editable=!!selected?.editable;
  for(const id of ['composeValidateButton','composeSaveButton','composeApplyButton']){
    const control=document.getElementById(id);
    if(control)control.disabled=composeBusy||!editable;
  }
}
function renderComposeBackups(items){
  const node=document.getElementById('composeBackups');if(!node)return;
  if(!items?.length){node.innerHTML='<div class="compose-backup-empty">Резервных копий пока нет.</div>';return;}
  node.innerHTML=items.map(item=>'<div class="compose-backup-row"><div><strong>'+escapeHtml(item.filename)+'</strong><small>'+formatServerBytes(item.size)+' · '+escapeHtml(new Date(item.created_at).toLocaleString('ru-RU'))+'</small></div><a href="/api/compose/backups/'+encodeURIComponent(item.filename)+'?project_id='+encodeURIComponent(composeProjectId)+'">Скачать</a></div>').join('');
}
function highlightComposeYaml(){
  const editor=document.getElementById('composeEditor');
  const layer=document.getElementById('composeHighlight');
  if(!editor||!layer)return;
  const source=editor.value;
  const pattern=/(^[ \t]*[A-Za-z0-9_.-]+(?=\s*:))|("(?:\\.|[^"\\])*"|'(?:''|[^'])*')|(#[^\n]*)|(\b(?:true|false|null|yes|no|on|off)\b)|(\b\d+(?:\.\d+)?\b)/gmi;
  let html='',last=0,match;
  while((match=pattern.exec(source))!==null){
    html+=escapeHtml(source.slice(last,match.index));
    const kind=match[1]?'key':match[2]?'string':match[3]?'comment':match[4]?'boolean':'number';
    html+='<span class="compose-token-'+kind+'">'+escapeHtml(match[0])+'</span>';
    last=pattern.lastIndex;
  }
  html+=escapeHtml(source.slice(last));
  layer.innerHTML=html+(source.endsWith('\n')?'\n':'');
  layer.scrollTop=editor.scrollTop;
  layer.scrollLeft=editor.scrollLeft;
}
async function loadComposeProjects(){
  const select=document.getElementById('composeProjectSelect');
  try{
    const data=await composeApi('/api/compose/projects');
    composeProjects=Array.isArray(data.projects)?data.projects:[];
    if(select){
      select.innerHTML=composeProjects.map(project=>'<option value="'+escapeHtml(project.id)+'">'+escapeHtml(project.name)+' · '+escapeHtml(project.id)+' ('+Number(project.running||0)+'/'+Number(project.containers||0)+' работает)</option>').join('');
      if(!composeProjects.some(project=>project.id===composeProjectId)&&composeProjects.length)composeProjectId=composeProjects[0].id;
      select.value=composeProjectId;
      select.disabled=composeProjects.length===0;
    }
    updateComposeProjectActions();
    const createButton=document.getElementById('composeCreateProjectButton');
    if(createButton)createButton.disabled=!data.creation_enabled;
    if(!composeProjects.length)throw new Error('Не найдены запущенные Compose-проекты с разрешёнными файлами.');
    await loadComposeConfig();
  }catch(error){
    composeSetMessage(error.message,true);
    const editor=document.getElementById('composeEditor');if(editor)editor.disabled=true;
  }
}
async function createComposeProject(){
  const editor=document.getElementById('composeEditor');
  if(editor&&editor.value!==composeOriginalContent&&!confirm('Есть несохранённые изменения. Создать проект и переключиться без сохранения?'))return;
  const projectId=prompt('Имя нового проекта (латиница, цифры, дефис или подчёркивание):');
  if(projectId===null)return;
  const slug=projectId.trim().toLowerCase();
  if(!/^[a-z0-9][a-z0-9_-]{0,62}$/.test(slug)){alert('Имя должно начинаться с латинской буквы или цифры и содержать только a-z, 0-9, дефис и подчёркивание.');return;}
  const button=document.getElementById('composeCreateProjectButton');
  if(button)button.disabled=true;
  try{
    const data=await composeApi('/api/compose/projects',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({project_id:slug})});
    composeProjectId=slug;
    await loadComposeProjects();
    composeSetMessage(data.message||'Новый Compose-проект создан.');
  }catch(error){composeSetMessage(error.message,true);}
  finally{if(button)button.disabled=false;}
}
async function selectComposeProject(projectId){
  if(composeBusy||!composeProjects.some(project=>project.id===projectId))return;
  const editor=document.getElementById('composeEditor');
  if(editor&&editor.value!==composeOriginalContent&&!confirm('Есть несохранённые изменения. Переключиться на другой проект без сохранения?')){
    const select=document.getElementById('composeProjectSelect');if(select)select.value=composeProjectId;
    return;
  }
  composeProjectId=projectId;
  updateComposeProjectActions();
  await loadComposeConfig();
}
async function loadComposeConfig(){
  if(composeBusy)return;
  composeSetBusy(true);composeSetMessage('');
  const editor=document.getElementById('composeEditor');
  try{
    const data=await composeApi('/api/compose/config?project_id='+encodeURIComponent(composeProjectId));
    composeOriginalContent=data.content;composeServerHash=data.sha256;composeValidatedContent=null;
    if(editor){editor.value=data.content;editor.disabled=!data.editable;highlightComposeYaml();}
    const fileStatus=document.getElementById('composeFileStatus');
    if(fileStatus)fileStatus.textContent=data.file+' · '+data.content.length.toLocaleString('ru-RU')+' символов'+(data.editable?'':' · только просмотр');
    const validation=document.getElementById('composeValidationStatus');
    if(validation)validation.textContent='Не проверен';
    renderComposeBackups(data.backups||[]);
    composeSetMessage(data.editable?'Файл проекта загружен. Изменения ещё не сохранены.':'Файл найден и доступен только для просмотра. Для редактирования подключите его каталог в Dashboard с правом записи.');
  }catch(error){
    if(editor){editor.value='';editor.disabled=true;}
    composeSetMessage(error.message,true);
    const fileStatus=document.getElementById('composeFileStatus');if(fileStatus)fileStatus.textContent='Файл недоступен';
  }finally{composeSetBusy(false);}
}
async function validateCompose(){
  if(composeBusy)return;
  const content=document.getElementById('composeEditor')?.value||'';
  composeSetBusy(true);composeSetMessage('');
  const status=document.getElementById('composeValidationStatus');
  try{
    const data=await composeApi('/api/compose/validate',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({content,project_id:composeProjectId})});
    composeValidatedContent=content;
    if(status)status.textContent='✓ Проверка пройдена';
    composeSetMessage(data.message||'YAML корректен.');
  }catch(error){
    composeValidatedContent=null;if(status)status.textContent='✕ Ошибка проверки';
    composeSetMessage(error.message,true);
  }finally{composeSetBusy(false);}
}
async function saveCompose(){
  if(composeBusy)return;
  const content=document.getElementById('composeEditor')?.value||'';
  if(!composeServerHash){composeSetMessage('Сначала загрузите Compose-файл.',true);return;}
  composeSetBusy(true);composeSetMessage('');
  try{
    const data=await composeApi('/api/compose/save',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({content,expected_sha256:composeServerHash,project_id:composeProjectId})});
    composeOriginalContent=content;composeServerHash=data.sha256;composeValidatedContent=content;
    const status=document.getElementById('composeValidationStatus');if(status)status.textContent='✓ Проверка пройдена';
    composeSetMessage('Файл сохранён. Резервная копия: '+data.backup+'. Контейнеры не перезапускались.');
    await loadComposeBackups();
  }catch(error){composeSetMessage(error.message,true);}
  finally{composeSetBusy(false);}
}
async function applyCompose(){
  if(composeBusy)return;
  const content=document.getElementById('composeEditor')?.value||'';
  if(content!==composeOriginalContent){composeSetMessage('Сначала сохраните изменения.',true);return;}
  if(composeValidatedContent!==content){composeSetMessage('Сначала выполните проверку YAML.',true);return;}
  const selectedProject=composeProjects.find(project=>project.id===composeProjectId);
  if(!confirm('Применить '+(selectedProject?.file||'Compose-файл')+' командой docker compose up -d?\n\nКонтейнеры проекта могут быть пересозданы. Резервная копия будет создана автоматически.'))return;
  composeSetBusy(true);composeSetMessage('Выполняется docker compose up -d…');
  try{
    let job=await composeApi('/api/compose/apply',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({expected_sha256:composeServerHash,project_id:composeProjectId})});
    if(!job.job_id)throw new Error('Сервер не вернул идентификатор операции Compose.');
    while(!['completed','failed'].includes(job.status)){
      composeSetMessage(job.message||'Docker Compose выполняется. Ожидайте завершения загрузки образов…');
      await new Promise(resolve=>setTimeout(resolve,2000));
      job=await composeApi('/api/compose/jobs/'+encodeURIComponent(job.job_id));
    }
    if(job.status==='failed')throw new Error(job.error||job.message||'Не удалось применить Compose.');
    composeSetMessage((job.message||'Конфигурация применена.')+(job.backup?' Резервная копия: '+job.backup+'.':'')+(job.output?'\n'+job.output:''));
    await loadComposeBackups();
    await loadComposeProjects();
  }catch(error){composeSetMessage(error.message,true);}
  finally{composeSetBusy(false);}
}
async function deleteComposeProject(){
  if(composeBusy)return;
  const project=composeProjects.find(item=>item.id===composeProjectId);
  if(!project?.managed){composeSetMessage('Удалять можно только пользовательские Compose-проекты.',true);return;}
  const editor=document.getElementById('composeEditor');
  const unsaved=!!editor&&editor.value!==composeOriginalContent;
  const warning=unsaved?'\n\nВ редакторе есть несохранённые изменения — они будут потеряны.':'';
  const confirmed=confirm('Удалить проект «'+project.name+'» ('+project.id+')?\n\nБудут удалены контейнеры, сети, Compose-файл и папка проекта. Docker volumes сохранятся.\n\nОбразы будут удалены только если Docker не обнаружит другие контейнеры, использующие их. Системные проекты защищены.'+warning);
  if(!confirmed)return;
  composeSetBusy(true);composeSetMessage('Удаление проекта…');
  try{
    const data=await composeApi('/api/compose/projects/'+encodeURIComponent(composeProjectId),{method:'DELETE'});
    composeBusy=false;
    await loadComposeProjects();
    const removed=(data.images_removed||[]).length;
    const kept=(data.images_kept||[]).map(item=>item.image);
    let message=(data.message||'Проект удалён.')+' Резервная копия: '+(data.backup||'создана')+'. Удалено образов: '+removed+'.';
    if(kept.length)message+=' Оставлены образы (используются другими контейнерами или недоступны): '+kept.join(', ')+'.';
    message+=' Резервные копии проекта сохранены: '+(data.backups_path||'');
    composeSetMessage(message);
  }catch(error){composeSetMessage(error.message,true);}
  finally{composeSetBusy(false);}
}
async function loadComposeBackups(){
  try{const data=await composeApi('/api/compose/backups?project_id='+encodeURIComponent(composeProjectId));renderComposeBackups(data.backups||[]);}
  catch(error){const node=document.getElementById('composeBackups');if(node)node.textContent=error.message;}
}
// END DOCKER COMPOSE MANAGER


function formatServerBytes(value){
  const bytes=Math.max(0,Number(value)||0);
  if(bytes<1024)return bytes.toFixed(0)+' B';
  const units=['KB','MB','GB','TB'];let n=bytes/1024,index=0;
  while(n>=1024&&index<units.length-1){n/=1024;index++;}
  return n.toFixed(n>=100?0:n>=10?1:2)+' '+units[index];
}
function formatServerDuration(value){
  let seconds=Math.max(0,Math.floor(Number(value)||0));
  const days=Math.floor(seconds/86400);seconds%=86400;
  const hours=Math.floor(seconds/3600);seconds%=3600;
  const minutes=Math.floor(seconds/60);
  return (days?days+' дн. ':'')+(hours?hours+' ч. ':'')+minutes+' мин.';
}
function serverSparkline(points,key,period){
  const data=points.map(point=>({at:Number(point.sampled_at)||0,value:Number(point[key])||0})).filter(point=>point.at>0);
  if(data.length<2)return '<div class="server-chart-empty">История собирается — первые точки появятся через минуту</div>';
  const maxPoints=300;
  const stride=Math.max(1,Math.ceil(data.length/maxPoints));
  const sampled=data.filter((point,index)=>index===0||index===data.length-1||index%stride===0);
  const coordinates=sampled.map((point,index)=>{
    const x=index/(sampled.length-1)*100;
    const y=94-Math.max(0,Math.min(100,point.value))/100*84;
    return x.toFixed(1)+','+y.toFixed(1);
  }).join(' ');
  const labels={'1h':'1 час назад','24h':'24 часа назад','7d':'7 дней назад'};
  const last=sampled[sampled.length-1];
  return '<svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img"><polyline points="'+coordinates+'" fill="none" stroke="currentColor" stroke-width="2.2" vector-effect="non-scaling-stroke" stroke-linecap="round" stroke-linejoin="round"/></svg><div class="server-chart-labels"><span>'+labels[period]+'</span><span>Последнее · '+last.value.toFixed(1)+'%</span></div>';
}
function renderServerHistoryCharts(){
  const cpu=document.getElementById('serverCpuChart');
  const memory=document.getElementById('serverMemoryChart');
  if(cpu)cpu.innerHTML=serverSparkline(serverHistoryPoints,'cpu_percent',serverHistoryPeriod);
  if(memory)memory.innerHTML=serverSparkline(serverHistoryPoints,'memory_used_percent',serverHistoryPeriod);
  const status=document.getElementById('serverHistoryStatus');
  if(status)status.textContent=serverHistoryPoints.length+' измерений · шаг 1 мин';
}
async function loadServerHistory(){
  const requestId=++serverHistoryRequest;
  const period=serverHistoryPeriod;
  try{
    const response=await fetch('/api/server/history?period='+encodeURIComponent(period),{cache:'no-store'});
    const data=await response.json().catch(()=>({}));
    if(!response.ok)throw new Error(data.detail||'Не удалось загрузить историю');
    if(requestId!==serverHistoryRequest)return;
    serverHistoryPoints=Array.isArray(data.points)?data.points:[];
    renderServerHistoryCharts();
  }catch(error){
    if(requestId!==serverHistoryRequest)return;
    const status=document.getElementById('serverHistoryStatus');
    if(status)status.textContent='Ошибка загрузки истории: '+error.message;
  }
}
function setServerHistoryPeriod(period){
  if(!['1h','24h','7d'].includes(period))return;
  serverHistoryPeriod=period;
  document.querySelectorAll('[data-server-period]').forEach(button=>{
    const active=button.dataset.serverPeriod===period;
    button.classList.toggle('active',active);
    button.setAttribute('aria-pressed',active?'true':'false');
  });
  loadServerHistory();
}
function renderServerMetrics(data){
  const overview=document.getElementById('serverOverview');if(!overview)return;
  const memory=data.memory||{},swap=data.swap||{},network=data.network||{};
  const cpu=Number(data.cpu_percent)||0,mem=Number(memory.used_percent)||0;
  const temp=Array.isArray(data.temperatures_celsius)?data.temperatures_celsius:[];
  const temperature=temp.length?Math.max(...temp).toFixed(1)+' °C':'Недоступна';
  document.getElementById('serverSubtitle').textContent=(data.hostname||'Сервер')+' · обновление каждые 30 секунд';
  overview.innerHTML=[
    ['CPU',cpu.toFixed(1)+'%','Загрузка процессора',cpu],
    ['RAM',mem.toFixed(1)+'%','Используется '+formatServerBytes(memory.used_bytes)+' / '+formatServerBytes(memory.total_bytes),mem],
    ['Uptime',formatServerDuration(data.uptime_seconds),'Время с последней загрузки',null],
    ['Температура',temperature,'Максимум среди доступных датчиков',null]
  ].map(([label,value,description,percent])=>'<article class="server-stat"><span>'+label+'</span><strong>'+value+'</strong><small>'+description+'</small>'+(percent===null?'':'<div class="server-meter"><i style="width:'+Math.max(0,Math.min(100,percent))+'%"></i></div>')+'</article>').join('');
  document.getElementById('serverCpuValue').textContent=cpu.toFixed(1)+'%';
  document.getElementById('serverMemoryValue').textContent=mem.toFixed(1)+'%';
  renderServerHistoryCharts();
  document.getElementById('serverLoadAverage').textContent='Load average: '+(data.load_average||[]).map(v=>Number(v).toFixed(2)).join(' · ');
  document.getElementById('serverSwapValue').textContent='Swap: '+formatServerBytes(swap.used_bytes)+' / '+formatServerBytes(swap.total_bytes)+' ('+(Number(swap.used_percent)||0).toFixed(1)+'%)';
  document.getElementById('serverNetwork').innerHTML='<div><span>↓ Приём</span><strong>'+formatServerBytes(network.rx_bytes_per_second)+'/с</strong></div><div><span>↑ Передача</span><strong>'+formatServerBytes(network.tx_bytes_per_second)+'/с</strong></div>';
  document.getElementById('serverTemperature').textContent=temperature;
  const disks=Array.isArray(data.disks)?data.disks:[];
  document.getElementById('serverDiskCount').textContent=disks.length+' разделов';
  document.getElementById('serverDisks').innerHTML=disks.length?disks.map(disk=>{
    const percent=Math.max(0,Math.min(100,Number(disk.used_percent)||0));
    return '<div class="server-disk"><div class="server-disk-heading"><strong>'+escapeHtml(disk.mount)+'</strong><span>'+percent.toFixed(1)+'%</span></div><div class="server-meter"><i style="width:'+percent+'%"></i></div><small>'+formatServerBytes(disk.used_bytes)+' занято из '+formatServerBytes(disk.total_bytes)+' · '+escapeHtml(disk.fstype||'')+'</small></div>';
  }).join(''):'<div class="docker-empty">Нет данных о дисковых разделах</div>';
  document.getElementById('serverUpdatedAt').textContent='Обновлено: '+new Date(data.checked_at||Date.now()).toLocaleTimeString('ru-RU');
  document.getElementById('serverMessage').textContent='';
}
async function loadServerMetrics(silent=false){
  const button=document.getElementById('serverRefreshButton');
  if(button)button.disabled=true;
  try{
    const response=await fetch('/api/server/metrics',{cache:'no-store'});
    const data=await response.json().catch(()=>({}));
    if(!response.ok)throw new Error(data.detail||'Не удалось получить метрики сервера');
    renderServerMetrics(data);
    await loadServerHistory();
  }catch(error){
    const message=document.getElementById('serverMessage');
    if(message)message.innerHTML='<div class="docker-empty error"><strong>Метрики сервера недоступны</strong><span>'+escapeHtml(error.message)+'</span><small>Проверьте доступ к системным файлам хоста /host/proc и /host/sys.</small></div>';
  }finally{if(button)button.disabled=false;}
}




async function registerPwa(){
  if(!('serviceWorker' in navigator)) return;
  try{
    const registration=await navigator.serviceWorker.register('/sw.js',{scope:'/'});
    registration.update().catch(()=>{});
  }catch(e){console.warn('PWA service worker registration failed',e)}
}

function setupPwaInstall(){
  const installButton=document.getElementById('pwaInstallButton');
  if(!installButton) return;
  const isStandalone=window.matchMedia && window.matchMedia('(display-mode: standalone)').matches || window.navigator.standalone===true;
  if(isStandalone){installButton.classList.add('hidden');return;}
  window.addEventListener('beforeinstallprompt',event=>{
    event.preventDefault();
    deferredPwaInstallPrompt=event;
    installButton.classList.remove('hidden');
  });
  window.addEventListener('appinstalled',()=>{
    deferredPwaInstallPrompt=null;
    installButton.classList.add('hidden');
  });
  installButton.addEventListener('click',async()=>{
    if(!deferredPwaInstallPrompt) return;
    deferredPwaInstallPrompt.prompt();
    try{await deferredPwaInstallPrompt.userChoice}catch(e){}
    deferredPwaInstallPrompt=null;
    installButton.classList.add('hidden');
  });
}

document.addEventListener('DOMContentLoaded',()=>{
  applyTileLayout(tileLayout);
  document.getElementById('navDashboard')?.addEventListener('click',()=>switchAppView('dashboard'));
  document.getElementById('navDocker')?.addEventListener('click',()=>switchAppView('docker'));
  document.getElementById('navServer')?.addEventListener('click',()=>switchAppView('server'));
  document.getElementById('navCompose')?.addEventListener('click',()=>switchAppView('compose'));
  document.getElementById('composeReloadButton')?.addEventListener('click',loadComposeConfig);
  document.getElementById('composeValidateButton')?.addEventListener('click',validateCompose);
  document.getElementById('composeSaveButton')?.addEventListener('click',saveCompose);
  document.getElementById('composeApplyButton')?.addEventListener('click',applyCompose);
  document.getElementById('composeEditor')?.addEventListener('input',()=>{
    composeValidatedContent=null;
    highlightComposeYaml();
    const status=document.getElementById('composeValidationStatus');if(status)status.textContent='Есть изменения';
  });
  document.getElementById('composeEditor')?.addEventListener('scroll',()=>{
    const editor=document.getElementById('composeEditor'),layer=document.getElementById('composeHighlight');
    if(editor&&layer){layer.scrollTop=editor.scrollTop;layer.scrollLeft=editor.scrollLeft;}
  });
  document.getElementById('serverRefreshButton')?.addEventListener('click',()=>loadServerMetrics());
  document.getElementById('dockerRefreshButton')?.addEventListener('click',()=>loadDockerContainers());
  document.getElementById('dockerContainerList')?.addEventListener('click',event=>{
    const button=event.target.closest('[data-docker-action]');
    if(button)runDockerContainerAction(button);
  });
  document.getElementById('dockerSearch')?.addEventListener('input',refreshDockerFilter);
  document.getElementById('dockerStateFilter')?.addEventListener('change',refreshDockerFilter);

  const searchField=document.getElementById('search');
  if(searchField){
    searchField.textContent='';
    searchField.addEventListener('input',renderApps);
    searchField.addEventListener('paste',()=>setTimeout(renderApps,0));
  }
  applyTheme(currentTheme,false);
  loadPreferences();
  const settingsButton=document.getElementById('settingsButton');
  if(settingsButton)settingsButton.addEventListener('click',openSettingsModal);
  const settingsModal=document.getElementById('settingsModal');
  if(settingsModal)settingsModal.addEventListener('click',event=>{if(event.target===settingsModal)closeSettingsModal()});
  const themeToggle=document.getElementById('themeToggle');
  if(themeToggle)themeToggle.addEventListener('click',toggleTheme);
  const themeSelect=document.getElementById('themeSelect');
  if(themeSelect)themeSelect.addEventListener('change',e=>applyTheme(e.target.value));
  const panelEditButton=document.getElementById('panelEditButton');
  if(panelEditButton)panelEditButton.addEventListener('click',()=>togglePanelEditMode());
  const panelEditCancel=document.getElementById('panelEditCancel');
  if(panelEditCancel)panelEditCancel.addEventListener('click',cancelPanelEditMode);
  const tileSize=document.getElementById('tileSize');
  if(tileSize)tileSize.addEventListener('change',updateTileSizePreview);
  const categorySelect=document.getElementById('categoryId');
  if(categorySelect)categorySelect.addEventListener('change',()=>fillGroupSelect());
  ['tileBgMode','tileBgColor','tileBgImage','tileOpacity','tileBlur','tileIconSize','tileTitleSize','tileTitleColor','tileDescriptionColor','tileUrlColor','tileShowDescription','tileShowUrl'].forEach(id=>{
    const el=document.getElementById(id);
    if(el)el.addEventListener(el.type==='range'||el.type==='checkbox'||el.type==='color'?'input':'change',updateTileAppearancePreview);
  });
  document.addEventListener('keydown',event=>{if(event.key==='Escape'){closeSettingsModal();closeModal();closeCategoryModal();closeGroupModal()}});
  (async()=>{
    await loadPreferences();
    await loadData();
  })().catch(e=>{console.error(e);document.getElementById('dashboard').innerHTML='<div class="empty">Ошибка загрузки Dashboard</div>'});
  loadBackgroundConfig();
  loadAppearanceConfig();
  startEmbyPolling();
  setupPwaInstall();
  registerPwa();
});

// The Dashboard search is a contenteditable element rather than a form input.
// This prevents browser/password-manager credential autofill from treating it as a username field.
window.addEventListener('pageshow',()=>{
  const searchField=document.getElementById('search');
  if(searchField)searchField.textContent='';
});


document.addEventListener("keydown",handleEmbeddedEscape);


// DASHBOARD CLOCK
(() => {
  const timeElement = document.getElementById('dashboardClockTime');
  const dateElement = document.getElementById('dashboardClockDate');

  if (!timeElement || !dateElement) return;

  const timeFormatter = new Intl.DateTimeFormat('ru-RU', {
    timeZone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hourCycle: 'h23'
  });

  const dateFormatter = new Intl.DateTimeFormat('ru-RU', {
    timeZone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    weekday: 'long',
    day: 'numeric',
    month: 'long',
    year: 'numeric'
  });

  function updateDashboardClock() {
    const now = new Date();
    timeElement.textContent = timeFormatter.format(now);
    dateElement.textContent = dateFormatter.format(now);
  }

  updateDashboardClock();
  setInterval(updateDashboardClock, 1000);
})();
// END DASHBOARD CLOCK
