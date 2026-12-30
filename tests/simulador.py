"""Simulador local de Google Flow, de la API de Gemini y de la API de Telegram.

Sirve para probar el bot completo sin gastar créditos ni tocar cuentas reales.
OJO: imita el comportamiento de Flow (sesión, ajustes, créditos, fallos, descargas),
pero NO es una copia exacta de su diseño; los selectores reales se calibran con `explorar`.
"""
from __future__ import annotations

from email.parser import BytesParser
from email.policy import HTTP
import base64
import os
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

COSTOS = {"Omni 1.2 Flash": 6, "Veo 3.1 - Lite": 10, "Veo 3.1 - Fast": 20, "Veo 3.1 - Quality": 100}

PAGINA_INICIO_SIN_SESION = """<!doctype html><html><body>
<h1>Flow</h1><p>Create with Flow</p>
<a href="/login" role="button">Crear con Google Flow</a>
</body></html>"""

# Flow real en inglés (inventario de la cuenta 2, 22 dic 2026)
EN_INGLES = [
    ("¡Hola Daniel! ¿Qué quieres crear?", "Let's make a video"),
    ("Banner promocional", "Promo banner"),
    ("Secciones de la página principal", "Homepage sections"),
    ("spark Flujos rápidos", "spark Quick Flows"), ("grid_view Proyectos", "grid_view Projects"),
    ("Crear video Turn", "Create Video Turn"),
    ("Describe el video que quieres", "Describe the video you want"),
    ("add Destino del proyecto Proyecto nuevo", "add Project destination New project"),
    ("add Proyecto nuevo", "add New project"),
    ("Configuración de agentes", "Agent settings"),
    ("Siempre info", "Always info"), ("Nunca info", "Never info"),
    ("Configuración predeterminada del video", "Default video settings"),
    ("resultado${st.n>1?'s':''}", "output${st.n>1?'s':''}"),
    ('aria-label="Atrás"', 'aria-label="Back"'), ("Texto editable", "Editable text"),
    ("Más opciones", "More options"), ("download Descargar", "download Download"),
    ("No se pudo completar la acción", "Couldn't complete the action"),
    ("No se puede dividir el clip mientras se genera", "Can't split the clip while it's generating"),
    ("¿Quieres que genere el video?", "Do you want me to generate the video?"),
]

PAGINA_APP = r"""<!doctype html><html><head><meta charset="utf-8"><style>
body{font-family:sans-serif} #panel,#menuModelo,#toast{display:none}
video{width:120px;height:200px;background:#000;margin:4px}
</style></head><body>
<header><span id="creditos"></span> credits</header>
<main id="inicio"><h2>Mis proyectos</h2><button id="nuevo">add New project</button></main>
<div id="bienv" role="dialog" style="display:none">
  <p id="bienvTexto">Experimenta y diseña herramientas de IA</p>
  <label><input type="checkbox" id="mkt"> Aceptar los correos electrónicos de marketing</label>
  <button id="salir">Salir</button><button id="sig">Siguiente</button>
</div>
<section id="proyecto" style="display:none">
  <div id="galeria"></div>
  <textarea placeholder="What do you want to create?" id="prompt"></textarea>
  <div id="miniCaja"></div>
  <button id="adjuntar" aria-label="Add ingredients to the prompt box">add</button>
  <input type="file" id="archivo" accept="image/*" style="display:none">
  <div id="dlgRef" style="display:none">
    <div role="tablist" aria-label="Category navigation"><span role="tab" id="tabAll">dashboard All</span><span role="tab" id="tabVoces">voice_selection Voices</span><span role="tab" id="tabPj">accessibility_new Personajes</span><span role="tab">Uploads</span></div>
    <div id="listaVoces" style="display:none"></div>
    <input aria-label="Search assets" id="buscaRef">
    <div id="gridRef"></div>
    <button id="agregarRef" style="display:none">Add to prompt</button>
    <button id="subirImg">upload Upload media</button></div>
  <div id="dlgDer" role="dialog" style="display:none;position:relative;z-index:70">Rights to use this image. Make sure you have the necessary rights.
    <button id="derNo">Cancel</button><button id="derSi">I agree</button></div>
  <button aria-label="Todos los elementos multimedia" id="secTodo">dashboard</button>
  <button aria-label="Personajes" id="secPjBtn">accessibility_new</button>
  <div id="secPj" style="display:none"><button id="pjNuevo">add Personaje nuevo</button><div id="pjLista"></div></div>
  <div id="pjForm" style="display:none">
    <div><textarea aria-label="Describe tu personaje…" id="pjDesc"></textarea><button id="pjGen">arrow_forward</button></div>
    <img id="pjImg" style="display:none;width:300px;height:400px">
    <button id="pjSubir">upload Subir</button><input type="file" id="pjArchivo" style="display:none">
    <input aria-label="Nombre del personaje" id="pjNombre" value="Personaje sin título" style="display:none">
    <button id="pjVoz" style="display:none">voice_selection Selecciona una voz</button>
    <div id="pjVoces" style="display:none"></div><button id="pjAgregarVoz" style="display:none">Agregar al personaje</button>
    <textarea aria-label="Describe cómo actúa tu personaje…" id="pjInfo"></textarea>
    <button id="pjListo">Listo</button></div>
  <button id="ajustes"><span id="nombreModelo">Veo 3.1 - Fast</span></button>
  <button id="generar" aria-label="Generate">arrow_forward</button>
</section>
<div id="toast" role="alert"></div>
<!-- los menús van al final del body, como en las apps reales -->
<div id="panel" role="dialog">
  <div role="tablist"><button role="tab" id="tabImg">Image</button><button role="tab" id="tabVid">Video</button></div>
  <div><button data-asp="16:9">crop_landscape Landscape</button><button data-asp="9:16">crop_portrait Portrait</button></div>
  <div role="radiogroup" aria-label="Outputs per prompt">
    <span role="radio" data-n="1">x1</span><span role="radio" data-n="2">x2</span>
    <span role="radio" data-n="3">x3</span><span role="radio" data-n="4">x4</span></div>
  <button id="abreModelo">Veo 3.1 - Fast arrow_drop_down</button>
</div>
<div id="menuModelo" role="listbox">
  <div role="option">Veo 3.1 - Lite</div><div role="option">Veo 3.1 - Fast</div><div role="option">Veo 3.1 - Quality</div>
</div>
<script>
const MODO = __MODO__;
var st = {modo:'Image', asp:'16:9', n:2, modelo:'Veo 3.1 - Fast'};
const $ = s => document.querySelector(s);
if (MODO.inicio_2026) {  // página de inicio real de dic 2026
  $('#inicio').innerHTML = `<h2>¡Hola Daniel! ¿Qué quieres crear?</h2>
    <div role="region" aria-label="Banner promocional"><button>Introducing Nano Banana 3</button>
      <button aria-label="Dismiss Introducing Nano Banana 3 banner">close</button></div>
    <div role="tablist" aria-label="Secciones de la página principal">
      <button role="tab" id="tRap">spark Flujos rápidos</button><button role="tab" id="tPro">grid_view Proyectos</button></div>
    <div id="pRap" role="tabpanel"><button id="crearVid">Crear video Turn your idea or image into a video clip</button>
      <div id="panelRapido" style="display:none"><div role="textbox" aria-label="Describe el video que quieres"></div>
      <button id="destino">add Destino del proyecto Proyecto nuevo keyboard_arrow_down</button></div></div>
    <div id="pPro" role="tabpanel" style="display:none"><button id="nuevo">add Proyecto nuevo</button></div>`;
  $('#tPro').onclick = () => { $('#pRap').style.display='none'; $('#pPro').style.display=''; };
  $('#tRap').onclick = () => { $('#pPro').style.display='none'; $('#pRap').style.display=''; };
  $('#crearVid').onclick = () => { $('#panelRapido').style.display=''; };
  $('#destino').onclick = () => { window.__destinoPulsado = true; };
}
async function creditos(){ const r = await fetch('/api/creditos'); $('#creditos').textContent = (await r.json()).creditos; }
creditos();
if (MODO.bienvenida) {
  let paso = 0; const b = $('#bienv'); b.style.display = 'block';
  const bloquea = e => { if (b.style.display === 'block' && !b.contains(e.target)) { e.stopPropagation(); e.preventDefault(); } };
  document.addEventListener('click', bloquea, true);   // el cartel tapa todo
  $('#salir').onclick = () => { fetch('/api/salir', {method: 'POST', body: '{}'}); };
  $('#sig').onclick = () => {
    paso++;
    if (paso === 1) { $('#bienvTexto').textContent = 'Novedades de Flow'; $('#sig').textContent = 'Entendido'; }
    else { b.style.display = 'none';
           fetch('/api/bienvenida', {method: 'POST', body: JSON.stringify({mkt: $('#mkt').checked})}); }
  };
}
let tt; function toast(t){ const e=$('#toast'); clearTimeout(tt); e.style.display='block'; e.textContent=t;
  tt = setTimeout(()=>{e.style.display='none'; e.textContent='';}, MODO.toast); }
$('#nuevo').onclick = () => { $('#inicio').style.display='none'; $('#proyecto').style.display='block'; };
$('#ajustes').onclick = () => { const p=$('#panel'); p.style.display = p.style.display==='block'?'none':'block'; $('#menuModelo').style.display='none'; };
$('#tabVid').onclick = () => st.modo='Video';
$('#tabImg').onclick = () => st.modo='Image';
document.querySelectorAll('[data-asp]').forEach(b => b.onclick = () => st.asp=b.dataset.asp);
document.querySelectorAll('[data-n]').forEach(b => b.onclick = () => st.n=+b.dataset.n);
$('#abreModelo').onclick = () => $('#menuModelo').style.display='block';
document.querySelectorAll('[role=option]').forEach(o => o.onclick = () => {
  st.modelo=o.textContent; $('#nombreModelo').textContent=st.modelo;
  $('#abreModelo').textContent = st.modelo + ' arrow_drop_down'; $('#menuModelo').style.display='none'; });
document.addEventListener('keydown', e => { if(e.key==='Escape'){ $('#panel').style.display='none'; $('#menuModelo').style.display='none'; }});
if (MODO.agente) {  // Flow con agente (dic 2026): ajustes en "Configuración de agentes"
  st = {modo:'Video', asp:'16:9', n:1, modelo:'Omni 1.2 Flash'}; let confirmar = 'Siempre';
  $('#ajustes').remove();
  const a = document.createElement('div');
  a.innerHTML = `<button id="cfgAg" aria-label="Configuración de agentes">settings_2</button>
   <div id="panelAg" style="display:none">
     <div role="radiogroup"><button role="radio" id="rSiempre">Siempre info</button><button role="radio" id="rNunca">Nunca info</button></div>
     <button id="vidDef"></button>
     <div id="subVid" style="display:none">
       <div role="radiogroup" aria-label="Modelo">
         <label><input type="radio" name="mod" class="m" value="Omni 1.2 Flash" checked> Omni 1.2 Flash</label>
         <label><input type="radio" name="mod" class="m" value="Veo 3.1 - Lite"> Veo 3.1 - Lite</label></div>
       <div role="radiogroup"><button role="radio" class="a" data-v="16:9">crop_16_9 16:9</button>
         <button role="radio" class="a" data-v="9:16">crop_9_16 9:16</button></div>
       <div role="radiogroup"><button role="radio" class="c" data-v="1">x1</button><button role="radio" class="c" data-v="2">x2</button>
         <button role="radio" class="c" data-v="3">x3</button><button role="radio" class="c" data-v="4">x4</button></div>
       <button id="atras2" aria-label="Atrás">arrow_back</button></div>
     <button id="atras" aria-label="Atrás">arrow_back</button></div>`;
  a.innerHTML = `<input aria-label="Texto editable" id="titulo" value="dic 19 - 17:31">` + a.innerHTML;
  a.style.display = 'none';
  $('#proyecto').prepend(a);
  // como en Flow real: el panel del agente aparece unos segundos después de crear el proyecto
  $('#nuevo').addEventListener('click', () => setTimeout(() => a.style.display = '', MODO.agente_tarde || 0));
  const pinta = () => $('#vidDef').textContent =
    `videocam Configuración predeterminada del video ${st.modelo}, ${st.asp}, ${st.n} resultado${st.n>1?'s':''} arrow_forward`;
  pinta();
  $('#cfgAg').onclick = () => $('#panelAg').style.display='block';
  $('#rSiempre').onclick = () => confirmar='Siempre'; $('#rNunca').onclick = () => { confirmar='Nunca'; window.__nunca=true; };
  $('#vidDef').onclick = () => { $('#subVid').style.display='block'; $('#vidDef').style.display='none'; };
  $('#atras2').onclick = () => { $('#subVid').style.display='none'; $('#vidDef').style.display=''; pinta(); };
  $('#atras').onclick = () => $('#panelAg').style.display='none';
  document.querySelectorAll('#subVid .m').forEach(b => b.onchange = () => st.modelo=b.value);
  document.querySelectorAll('#subVid .a').forEach(b => b.onclick = () => st.asp=b.dataset.v);
  document.querySelectorAll('#subVid .c').forEach(b => b.onclick = () => st.n=+b.dataset.v);
  // 25 dic: como en Flow real, el panel no tiene resolución ni duración: Omni las toma del pedido
  if (MODO.chip_omni) {   // sugerencia del agente que, si se toca, genera un video barato
    const c = document.createElement('button'); c.textContent = 'Generar con Omni 1.2 Flash (6s, 360p — 6 créditos) prompt_suggestion';
    c.onclick = () => fetch('/api/generar', {method:'POST', body: JSON.stringify({...st, n:1, res:'360p', prompt:'CHIP'})});
    document.body.prepend(c);
  }
  window.__confirmar = () => confirmar;
  if (MODO.sin_ajustes) $('#cfgAg').remove();
}
const cierraEditor = () => { const e = document.getElementById('editor'); if (e) e.remove(); };
window.addEventListener('popstate', cierraEditor);
document.addEventListener('keydown', ev => { if (ev.key === 'Escape') cierraEditor(); });
let adjuntos = [];
let pendiente = null;
const fondo = document.createElement('div'); fondo.className = 'cdk-overlay-backdrop';
fondo.style.cssText = 'position:fixed;inset:0;z-index:50;display:none;background:rgba(0,0,0,.3)';
document.body.appendChild(fondo);
const panel = (abrir) => { $('#dlgRef').style.display = abrir ? 'block' : 'none'; $('#adjuntar').textContent = abrir ? 'close' : 'add';
  $('#dlgRef').style.position = 'relative'; $('#dlgRef').style.zIndex = 60;
  fondo.style.display = abrir ? 'block' : 'none'; fondo.classList.toggle('cdk-overlay-backdrop-showing', abrir);
  // como Flow real: el panel se vuelve a abrir en la última pestaña (en Voces/Personajes no hay "Upload media")
  if (abrir) $('#subirImg').style.display = (window.__tabPanel === 'pj' || window.__tabPanel === 'voz') ? 'none' : 'inline';
  if (abrir && window.__tabPanel === 'pj') $('#tabPj').onclick(); };
fondo.onclick = () => panel(false);
document.addEventListener('keydown', ev => { if (ev.key === 'Escape' && $('#dlgRef').style.display !== 'none') panel(false); });
$('#adjuntar').onclick = () => panel($('#dlgRef').style.display === 'none');
$('#subirImg').onclick = () => { $('#archivo').click(); };
$('#archivo').onchange = () => { pendiente = $('#archivo').files[0].name; $('#archivo').value = '';
  $('#dlgDer').style.display = 'block'; };
$('#derNo').onclick = () => { $('#dlgDer').style.display = 'none'; pendiente = null; };
$('#derSi').onclick = () => { $('#dlgDer').style.display = 'none'; window.__derechos = (window.__derechos||0) + 1;
  const nombre = pendiente; const fila = document.createElement('div'); fila.textContent = nombre + ' Image';
  fila.onclick = () => { $('#agregarRef').style.display = 'inline'; $('#agregarRef').dataset.nombre = nombre; };
  $('#gridRef').appendChild(fila); };
$('#tabVoces').onclick = () => { window.__tabPanel = 'voz'; const l = $('#listaVoces'); l.innerHTML = ''; l.style.display = 'block';
  $('#subirImg').style.display = 'none';   // en Voces no aparece "Upload media" (como en Flow real)
  for (const v of ['Achernar', 'Aoede', 'Charon', 'Despina', 'Algieba', 'Alnilam', 'Fenrir']) {
    const d = document.createElement('div'); d.innerHTML = '<span>' + v + '</span><span>Male, firm, mid pitch</span>';
    d.onclick = () => { $('#agregarRef').style.display = 'inline'; $('#agregarRef').dataset.nombre = 'voz:' + v; };
    l.appendChild(d); } };
$('#agregarRef').onclick = () => { adjuntos.push($('#agregarRef').dataset.nombre);
  const t = document.createElement('img'); t.src = 'data:image/gif;base64,R0lGODlhAQABAAAAACw=';
  t.style.width = '10px'; t.style.height = '10px'; $('#miniCaja').appendChild(t);
  $('#agregarRef').style.display = 'none'; $('#gridRef').innerHTML = ''; $('#listaVoces').style.display = 'none'; panel(false); };
// 25 dic: sección Personajes de Flow (subir foto → nombre → voz → Listo) y pestaña Personajes del panel
window.__personajes = [];
$('#secPjBtn').onclick = () => { $('#secPj').style.display = 'block'; };
$('#secTodo').onclick = () => { $('#secPj').style.display = 'none'; };
$('#pjNuevo').onclick = () => { $('#pjForm').style.display = 'block'; $('#pjVoz').style.display = 'none';
  $('#pjNombre').style.display = 'none'; $('#pjNombre').value = 'Personaje sin título'; delete $('#pjForm').dataset.voz;
  $('#pjImg').style.display = 'none'; window.__pjDesc = ''; };
$('#pjGen').onclick = () => { if (!$('#pjDesc').value) return; window.__pjDesc = $('#pjDesc').value; $('#pjDesc').value = '';
  setTimeout(() => { const c = document.createElement('canvas'); c.width = 300; c.height = 400; const x = c.getContext('2d');
    for (let i = 0; i < 4000; i++) { x.fillStyle = `hsl(${Math.random()*360},70%,50%)`; x.fillRect(Math.random()*300, Math.random()*400, 6, 6); }
    $('#pjImg').src = c.toDataURL(); $('#pjImg').style.display = 'block';
    $('#pjVoz').style.display = 'inline'; $('#pjNombre').style.display = 'inline'; }, 1200); };
$('#pjSubir').onclick = () => $('#pjArchivo').click();
$('#pjArchivo').onchange = () => { $('#pjArchivo').value = '';
  setTimeout(() => { $('#pjVoz').style.display = 'inline'; $('#pjNombre').style.display = 'inline'; }, 800); };
$('#pjVoz').onclick = () => { const l = $('#pjVoces'); l.innerHTML = ''; l.style.display = 'block';
  for (const v of ['Aoede', 'Alnilam', 'Charon', 'Algieba', 'Achird', 'Despina', 'Gacrux', 'Leda']) { const d = document.createElement('div');
    d.innerHTML = '<span>' + v + '</span>'; d.firstChild.onclick = () => { $('#pjForm').dataset.voz = v;
      $('#pjAgregarVoz').style.display = 'inline'; }; l.appendChild(d); } };
$('#pjAgregarVoz').onclick = () => { $('#pjVoces').style.display = 'none'; $('#pjAgregarVoz').style.display = 'none'; };
$('#pjListo').onclick = () => { $('#pjForm').style.display = 'none';
  if ($('#pjNombre').style.display === 'none') return;   // sin foto no hay personaje
  const p = {nombre: $('#pjNombre').value, voz: $('#pjForm').dataset.voz || '', info: $('#pjInfo').value, desc: window.__pjDesc || ''};
  window.__personajes.push(p); fetch('/api/personaje', {method: 'POST', body: JSON.stringify(p)});
  const t = document.createElement('div'); t.textContent = 'accessibility_new ' + p.nombre; $('#pjLista').appendChild(t); };
$('#tabPj').onclick = () => { window.__tabPanel = 'pj'; const l = $('#listaVoces'); l.innerHTML = ''; l.style.display = 'block';
  $('#subirImg').style.display = 'none';
  for (const p of window.__personajes) {
    const d = document.createElement('div'); d.innerHTML = '<span>' + p.nombre + '</span><span>Carácter</span>';
    d.onclick = () => { $('#agregarRef').style.display = 'inline'; $('#agregarRef').dataset.nombre = 'pj:' + p.nombre; };
    l.appendChild(d); } };
$('#tabAll').onclick = () => { window.__tabPanel = 'all'; $('#listaVoces').style.display = 'none';
  $('#subirImg').style.display = 'inline'; };
let clicsIgnorados = 0;
$('#prompt').addEventListener('keydown', ev => {
  if (ev.key === 'Enter' && !ev.shiftKey && MODO.agente) { ev.preventDefault(); window.__enviarPorEnter = true; $('#generar').onclick(); }
});
$('#generar').onclick = async () => {
  const prompt = $('#prompt').value; if(!prompt) return;
  const porEnter = window.__enviarPorEnter; window.__enviarPorEnter = false;
  if (MODO.ignora_clics && !porEnter && clicsIgnorados < MODO.ignora_clics) { clicsIgnorados++; return; }  // 23 dic
  if (MODO.agente && window.__confirmar() === 'Siempre') { toast('¿Quieres que genere el video?'); return; }
  if (MODO.agente_sordo) return;              // el agente no recibe nada
  if (MODO.agente_pocos_creditos) {   // 25 dic: no alcanza y ofrece otro modelo más barato
    $('#prompt').value = '';
    const b = document.createElement('div'); b.className = 'chat';
    b.innerText = prompt + '\n\nNecesitas 10 créditos para generar este video con Veo 3.1 - Lite, pero solo te quedan 6 créditos. ¿Prefieres generar con Omni 1.2 Flash (6s, 360p — 6 créditos)?';
    document.body.appendChild(b); return;
  }
  if (MODO.agente_error && !window.__errorDado) {   // 26 dic: "Se produjo un error. Vuelve a intentarlo" + Reintentar
    window.__errorDado = true; $('#prompt').value = '';
    const b = document.createElement('div'); b.className = 'chat';
    b.innerText = prompt + '\n\nSe produjo un error. Vuelve a intentarlo.';
    const r = document.createElement('button'); r.textContent = 'Reintentar';
    r.onclick = () => { r.remove(); $('#prompt').value = prompt; window.__enviarPorEnter = true; $('#generar').onclick(); };
    b.appendChild(r); document.body.appendChild(b); return;
  }
  if (MODO.agente_pregunta && !window.__preguntado) {   // 24 dic: el agente contesta con una pregunta
    window.__preguntado = true; $('#prompt').value = '';
    const b = document.createElement('div'); b.className = 'chat';
    b.innerText = prompt + '\n\nTienes referencias de audio sin imagen. ¿Cómo prefieres continuar? Puedes indicarme si quieres generar el video sin ellas.';
    document.body.appendChild(b); return;
  }
  if (MODO.agente && MODO.borra_tarde) setTimeout(() => { $('#prompt').value = ''; }, 40000);   // lo recibe, pero tarda en vaciar la caja
  else if (MODO.agente) $('#prompt').value = '';   // "Borrar la instrucción al enviar"
  const r = await fetch('/api/generar', {method:'POST', body: JSON.stringify({...st, prompt, adjuntos})});
  adjuntos = []; $('#miniCaja').innerHTML = '';
  const j = await r.json();
  if (MODO.agente && MODO.agente_sin_video) { creditos(); return; }   // el agente contesta pero no hace video
  if (MODO.agente && MODO.bloquear_si && prompt.includes(MODO.bloquear_si)) {   // filtro de seguridad de Google
    const t = document.createElement('flow-grid-tile-container'); t.setAttribute('role', 'group');
    t.innerHTML = MODO.falla_audio
      ? `<div>warning</div><div>No se pudo completar la acción</div><div>No se pudo generar el audio. Prueba con otra o envíanos comentarios.</div>`
      : `<div>warning</div><div>No se pudo completar la acción</div>
      <div>This result was blocked because it may include a minor in an unsafe context.</div>`;
    $('#galeria').prepend(t); creditos(); return;
  }
  if (MODO.agente && !j.error) {   // Flow con agente: miniatura que "se genera" y luego se abre
    for (const url of j.clips) {
      const t = document.createElement('flow-grid-tile-container');
      t.setAttribute('role', 'group'); t.setAttribute('aria-label', 'Toddlers acting in telenovela drama');
      t.innerHTML = `<div>play_circle</div><div class="pct">18%</div><button class="abrir" aria-label="Toddlers acting in telenovela drama">▣</button>
        <button class="mas" aria-label="Más opciones">⋮</button>`;
      if (MODO.aviso_falso) {   // 25 dic: un aviso que parece bloqueo y a los segundos es un video normal
        const ic = t.firstElementChild; ic.textContent = "warning Couldn't complete";
        setTimeout(() => { ic.textContent = 'play_circle'; }, 3000);
      }
      $('#galeria').prepend(t);
      let listo = false;
      setTimeout(() => { t.querySelector('.pct').textContent = ''; listo = true; }, MODO.retraso || 0);
      t.querySelector('.abrir').onclick = () => {
        if (MODO.tile_menu) return;   // en esta variante solo se baja con Más opciones
        history.pushState({}, '', location.pathname + '#editor');
        const ed = document.createElement('div'); ed.id = 'editor';
        ed.innerHTML = listo ? `<video controls src="${url}"></video>`
          : `<video></video><button aria-label="No se puede dividir el clip mientras se genera">content_cut</button>`;
        document.body.appendChild(ed);
      };
      t.querySelector('.mas').onclick = () => {
        const m = document.createElement('div'); m.setAttribute('role', 'menu');
        m.innerHTML = `<button role="menuitem">download Descargar</button>`; document.body.appendChild(m);
        m.querySelector('button').onclick = () => { const a = document.createElement('a');
          a.href = url; a.download = 'clip.mp4'; document.body.appendChild(a); a.click(); m.remove(); };
      };
    }
    creditos(); return;
  }
  setTimeout(async () => {
    if (j.error === 'credits') { toast("You don't have enough credits"); return; }
    if (j.error === 'inusual') { toast("Failed. We noticed some unusual activity. Please visit the Help Centre."); return; }
    if (j.error === 'failed') { toast('Generation failed. Please try again.'); return; }
    if (MODO.duplicar_viejo && document.querySelectorAll('video').length) {
      // Flow re-renderiza un clip viejo con otra URL antes de mostrar el nuevo
      const viejo = document.querySelector('video');
      const v2 = document.createElement('video');
      v2.src = MODO.blob ? URL.createObjectURL(await (await fetch(viejo.dataset.orig)).blob())
                         : viejo.dataset.orig + '?v=' + Date.now();
      v2.dataset.orig = viejo.dataset.orig;
      $('#galeria').appendChild(v2);
      await new Promise(r => setTimeout(r, 2500));
    }
    for (const url of j.clips) {
      const v = document.createElement('video'); v.controls = true; v.dataset.orig = url;
      if (MODO.blob) { const b = await (await fetch(url)).blob(); v.src = URL.createObjectURL(b); }
      else v.src = url;
      const card = document.createElement('div'); card.textContent = prompt;  // Flow repite el prompt
      card.appendChild(v); $('#galeria').appendChild(card);
    }
    creditos();
  }, MODO.retraso);
};
</script></body></html>"""


class Estado:
    def __init__(self, clips: list[str], creditos: int = 50):
        self.clips = clips          # rutas mp4 que "genera" Flow
        self.creditos = creditos
        self.creditos_cuenta: dict[str, int] = {}
        self.personajes: list[dict] = []
        self.generaciones = []      # lo que pidió el bot (para revisar en los tests)
        self.siguiente = 0
        self.modo = {"blob": False, "retraso": 1500, "toast": 2500, "duplicar_viejo": False, "bienvenida": False}
        self.bienvenida = None    # lo que respondió el bot al cartel de bienvenida
        self.salio = False
        self.rechazar_si_contiene = None   # palabra que hace que Flow rechace la escena
        self.fallar_prompts_con = "FALLA_SIEMPRE"
        self.gemini = {"llamadas": [], "respuesta": None, "rotos": set(), "envoltura": False}
        self.telegram = []          # (metodo, datos, {campo: bytes})
        self.updates = []           # mensajes que "escribe" el usuario al bot


def _biblia_falsa() -> dict:
    caps = [{"n": i, "escenario": "taller" if i % 2 else "mansion", "personajes": ["Rodrigo", "Valeria", "Leonardo"],
             "sinopsis": f"Capítulo {i}: Rodrigo descubre una pista nueva sobre la herencia",
             "termina_en": f"suspenso {i}"} for i in range(1, 7)]
    return {"titulo": "La herencia del taller", "premisa": "Rodrigo quiere a Valeria pero no sabe que es heredero",
            "conflicto_central": "Leonardo quiere la herencia.",
            "personajes": {"Rodrigo": {"quiere": "a Valeria", "secreto": "es heredero", "relaciones": "novio de Valeria"}},
            "escenarios": {"taller": "small mechanic workshop, gray walls, red tool cabinet, warm lamp",
                           "mansion": "luxury living room, white marble floor, gold lamps, big window"},
            "capitulos": caps}


def _respuesta_gemini(n: int, parte: int = 1, pedido: str = "") -> dict:
    escenas = []
    # como un guionista de verdad: usa los actores del ELENCO que le dan (cada novela tiene el suyo)
    bloque = pedido.split("ELENCO", 1)[1][:2500] if "ELENCO" in pedido else ""
    nombres = list(dict.fromkeys(re.findall(r"\n- ([^:\n]+):", bloque)))[:3] or ["Rodrigo", "Valeria", "Leonardo"]
    while len(nombres) < 3:
        nombres.append(nombres[0])
    for i in range(n):
        habla = nombres[i % 3]
        escenas.append({
            "rol": "x",
            "personajes": [habla, nombres[(i + 1) % 3]],
            "habla": habla, "escenario": "taller",
            "dialogo": f"Escena {i + 1}: ¡Tú me engañaste con la de la guardería!",
            "accion": f"{habla} points angrily at the other baby in a luxury nursery, close-up shot {i + 1}",
        })
    return {"historia": "El biberón de la discordia", "titulo": f"El biberón de la discordia",
            "gancho_pantalla": "¿de quién es este biberón?", "pregunta_comentarios": "¿Quién crees que fue?",
            "descripcion": "Drama #babynovela #bebes", "resumen": f"Resumen de la parte {parte}.",
            "cliffhanger": f"Secreto pendiente de la parte {parte}", "escenas": escenas,
            "escenarios": {"taller": "small mechanic workshop, gray walls, red tool cabinet, warm lamp, evening"}}


def crear_servidor(estado: Estado) -> ThreadingHTTPServer:
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _enviar(self, codigo, cuerpo, tipo="application/json", extra=None):
            datos = cuerpo if isinstance(cuerpo, bytes) else (
                json.dumps(cuerpo).encode() if tipo == "application/json" else cuerpo.encode())
            self.send_response(codigo)
            self.send_header("Content-Type", tipo)
            self.send_header("Content-Length", str(len(datos)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(datos)

        def _sesion(self):
            return re.search(r"(^|; )sesion=\d", self.headers.get("Cookie") or "") is not None

        def _cuenta(self) -> str:
            m = re.search(r"(?:^|; )sesion=(\d)", self.headers.get("Cookie") or "")
            return m.group(1) if m else "1"

        def do_GET(self):
            p = self.path.split("?")[0]
            cookies = self.headers.get("Cookie") or ""
            if p.startswith("/fb/") and estado.modo.get("fb_checkpoint"):   # Facebook pide verificar
                return self._enviar(302, b"", "text/plain", {"Location": "/checkpoint/1501092823525282/"})
            if p.startswith("/checkpoint/"):
                return self._enviar(200, b"<html><body><h1>Confirma tu identidad</h1></body></html>", "text/html")
            if p.startswith("/fb/"):   # Facebook falso: con sesión pone la cookie c_user
                if estado.modo.get("fb_sesion"):
                    return self._enviar(200, b"<html><body><h1>Inicio de Facebook</h1>"
                                        b"<button>Crear reel</button></body></html>", "text/html",
                                        {"Set-Cookie": "c_user=123; Path=/; Max-Age=999999"})
                return self._enviar(200, b"<html><body><form><input name=email><input name=pass type=password>"
                                    b"</form></body></html>", "text/html",
                                    {"Set-Cookie": "c_user=; Path=/; Max-Age=0"})
            if p == "/login":
                # Como el Flow real: la sesión de Flow es "de navegador" (se borra al cerrarlo),
                # la de Google es persistente. Con Google recordado, Flow entra solo.
                cta = re.search(r"cuenta=(\d)", self.path) or re.search(r"(?:^|; )google=(\d)", cookies)
                cta = cta.group(1) if cta else "1"
                if "iniciar=1" in self.path or re.search(r"(^|; )google=\d", cookies):
                    if (estado.modo.get("elegir_cuenta") and "iniciar=1" not in self.path
                            and "elegida=1" not in self.path):
                        return self._enviar(302, b"", "text/plain", {"Location": "/accounts.google.com/chooser"})
                    extra = {"Location": "/fx/tools/flow"}
                    self.send_response(302)
                    self.send_header("Set-Cookie", f"google={cta}; Path=/; Max-Age=31536000")
                    self.send_header("Set-Cookie", f"sesion={cta}; Path=/")
                    self.send_header("Location", extra["Location"])
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                return self._enviar(302, b"", "text/plain", {"Location": "/accounts.google.com/v3/signin"})
            if p == "/accounts.google.com/v3/signin":
                return self._enviar(200, "<html><body><h1>Iniciar sesión</h1><input type='email'>"
                                         "<input type='password'></body></html>", "text/html")
            if p == "/accounts.google.com/chooser":
                return self._enviar(200, "<html><body><h1>Elige una cuenta</h1>"
                                         "<a href='/login?elegida=1'>Daniel Garcia danielyeyeco@gmail.com</a>"
                                         "</body></html>", "text/html")
            if p.startswith("/fx/tools/flow"):
                if not self._sesion():
                    return self._enviar(200, PAGINA_INICIO_SIN_SESION, "text/html")
                modo = dict(estado.modo)
                if self._cuenta() in modo.get("sin_ajustes_cuentas", ()):
                    modo["sin_ajustes"] = True   # esta cuenta no muestra los ajustes (Flow distinto o roto)
                if self._cuenta() in modo.get("ingles_cuentas", ()):
                    modo["ingles"] = True
                pagina = PAGINA_APP.replace("__MODO__", json.dumps(modo))
                if modo.get("ingles"):   # cuenta de Google en inglés: Flow sale en inglés
                    for es, en in EN_INGLES:
                        pagina = pagina.replace(es, en)
                return self._enviar(200, pagina, "text/html")
            if p == "/v1beta/models":
                return self._enviar(200, {"models": [
                    {"name": f"models/{m}", "supportedGenerationMethods": ["generateContent"]}
                    for m in estado.gemini.get("lista", [])]})
            if p == "/api/creditos":
                return self._enviar(200, {"creditos": estado.creditos})
            m = re.match(r"/clips/(\d+)\.mp4", p)
            if m:
                if not self._sesion():
                    return self._enviar(403, {"error": "sin sesion"})
                ruta = estado.clips[int(m.group(1)) % len(estado.clips)]
                return self._enviar(200, Path(ruta).read_bytes(), "video/mp4")
            self._enviar(404, {"error": "no existe"})

        def do_POST(self):
            largo = int(self.headers.get("Content-Length") or 0)
            if self.path == "/api/bienvenida":
                estado.bienvenida = json.loads(self.rfile.read(largo))
                return self._enviar(200, {})
            if self.path == "/api/personaje":
                estado.personajes.append(json.loads(self.rfile.read(largo)))
                return self._enviar(200, {})
            if self.path == "/api/salir":
                self.rfile.read(largo)
                estado.salio = True
                return self._enviar(200, {})
            if self.path == "/api/generar":
                j = json.loads(self.rfile.read(largo))
                estado.generaciones.append(j)
                costo = COSTOS[j["modelo"]] * j["n"]
                if j.get("res") is None:
                    j["res"] = "720p" if "720p" in j["prompt"] else "360p"
                if j["modelo"] == "Omni 1.2 Flash" and j.get("res") == "720p":
                    costo = 24 * j["n"]
                if estado.fallar_prompts_con in j["prompt"]:
                    return self._enviar(200, {"error": "failed"})
                if estado.rechazar_si_contiene and re.search(estado.rechazar_si_contiene, j["prompt"]):
                    return self._enviar(200, {"error": "failed"})
                j["cuenta"] = self._cuenta()
                if j["cuenta"] in estado.modo.get("inusual_cuentas", ()):
                    return self._enviar(200, {"error": "inusual"})
                bolsa = estado.creditos_cuenta   # créditos por cuenta, si la prueba los define
                disponibles = bolsa.get(j["cuenta"], 0) if bolsa else estado.creditos
                if j["modo"] != "Video" or disponibles < costo:
                    return self._enviar(200, {"error": "credits"})
                if bolsa:
                    bolsa[j["cuenta"]] -= costo
                else:
                    estado.creditos -= costo
                urls = []
                for _ in range(j["n"]):
                    urls.append(f"/clips/{estado.siguiente}.mp4")
                    estado.siguiente += 1
                return self._enviar(200, {"clips": urls})

            m = re.match(r"/v1beta/models/([^:?]+):generateContent", self.path)
            if m:
                cuerpo = json.loads(self.rfile.read(largo))
                modelo = m.group(1)
                partes = cuerpo["contents"][0]["parts"]
                if "IMAGE" in (cuerpo.get("generationConfig") or {}).get("responseModalities", []):
                    estado.gemini.setdefault("fotos", []).append(modelo)   # foto del elenco
                    if estado.modo.get("sin_fotos"):
                        return self._enviar(400, {"error": {"message": "no image model"}})
                    png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + os.urandom(8000)).decode()
                    return self._enviar(200, {"candidates": [{"content": {"parts": [
                        {"inlineData": {"mimeType": "image/png", "data": png}}]}}]})
                textos = " ".join(p.get("text", "") for p in partes)
                if "capítulo COMPLETO" in textos:   # el director: Gemini ve el episodio terminado
                    estado.gemini["episodios_vistos"] = estado.gemini.get("episodios_vistos", 0) + 1
                    texto = json.dumps({"se_entiende": True, "que_pasa": "Rodrigo descubre la herencia",
                                        "gancho_primeros_3s": "bueno", "problemas": ["el final es lento"]})
                    return self._enviar(200, {"candidates": [{"content": {"parts": [{"text": texto}]}}]})
                if "como supervisor de estudio" in textos:   # Gemini mira el clip completo (video + audio)
                    assert any(p.get("inline_data", {}).get("mime_type") == "video/mp4" for p in partes)
                    estado.gemini["videos_vistos"] = estado.gemini.get("videos_vistos", 0) + 1
                    texto = json.dumps({"lo_que_pasa": "Rodrigo habla con Valeria en el taller", "dialogo_oido": "hola",
                                        "labios_sincronizados": True, "voces_coherentes": True,
                                        "personas_en_cuadro": 2, "problemas": []})
                    return self._enviar(200, {"candidates": [{"content": {"parts": [{"text": texto}]}}]})
                if any("inline_data" in p for p in partes):   # transcripción del audio de un clip
                    pedido = partes[-1]["text"]
                    esperado = re.search(r'el guion decía: "(.*?)"\.', pedido, re.S).group(1)
                    estado.gemini.setdefault("audios", []).append(esperado)
                    dicho = estado.gemini.get("dicho") or esperado
                    texto = json.dumps({"texto": dicho, "hay_voz": True}, ensure_ascii=False)
                    return self._enviar(200, {"candidates": [{"content": {"parts": [{"text": texto}]}}]})
                estado.gemini["llamadas"].append(modelo)
                modo_clave = estado.gemini.get("clave")
                trae_param = "key=" in self.path
                if modo_clave == "solo_param" and not trae_param:
                    return self._enviar(401, {"error": {"status": "UNAUTHENTICATED", "message": "x",
                                                        "details": [{"reason": "ACCESS_TOKEN_TYPE_UNSUPPORTED"}]}})
                clave_usada = self.headers.get("x-goog-api-key") or (re.search(r"key=([^&]+)", self.path) or [0, ""])[1]
                estado.gemini.setdefault("claves", []).append(clave_usada)
                if clave_usada in estado.gemini.get("claves_saturadas", ()):
                    return self._enviar(503, {"error": {"status": "UNAVAILABLE", "message": "overloaded"}})
                if modo_clave == "mala":
                    return self._enviar(401, {"error": {"status": "UNAUTHENTICATED", "message": "API key not valid",
                                                        "details": [{"reason": "API_KEY_INVALID"}]}})
                if modelo in estado.gemini["rotos"]:
                    return self._enviar(404, {"error": {"message": "model not found"}})
                pedido = cuerpo["contents"][0]["parts"][0]["text"]
                estado.gemini.setdefault("pedidos", []).append(pedido)
                if "como supervisor de estudio" in pedido:   # Gemini mira el clip completo
                    estado.gemini.setdefault("videos_vistos", 0)
                    estado.gemini["videos_vistos"] += 1
                    texto = json.dumps({"lo_que_pasa": "Rodrigo habla con Valeria en el taller", "dialogo_oido": "hola",
                                        "labios_sincronizados": True, "voces_coherentes": True,
                                        "personas_en_cuadro": 2, "problemas": []})
                    return self._enviar(200, {"candidates": [{"content": {"parts": [{"text": texto}]}}]})
                if "BIBLIA de la temporada" in pedido:   # plan de la novela
                    estado.gemini.setdefault("biblias", []).append(pedido)
                    texto = json.dumps(_biblia_falsa(), ensure_ascii=False)
                    return self._enviar(200, {"candidates": [{"content": {"parts": [{"text": texto}]}}]})
                n = int(re.search(r"exactamente (\d+) escenas", pedido).group(1))
                parte = int((re.search(r"PARTE (\d+)", pedido) or re.search(r"CAPÍTULO (\d+)", pedido)).group(1))
                resp = estado.gemini["respuesta"] or _respuesta_gemini(n, parte, pedido)
                texto = json.dumps(resp, ensure_ascii=False)
                if estado.gemini["envoltura"]:
                    texto = "Aquí tienes:\n```json\n" + texto + "\n```"
                return self._enviar(200, {"candidates": [{"content": {"parts": [{"text": texto}]}}]})

            m = re.match(r"/bot([^/]+)/(\w+)", self.path)
            if m:
                tipo = self.headers.get("Content-Type", "")
                datos, archivos = {}, {}
                if tipo.startswith("multipart/form-data"):
                    crudo = self.rfile.read(largo)
                    msg = BytesParser(policy=HTTP).parsebytes(
                        f"Content-Type: {tipo}\r\n\r\n".encode() + crudo)
                    for parte in msg.iter_parts():
                        nombre = parte.get_param("name", header="content-disposition")
                        if parte.get_filename():
                            archivos[nombre] = parte.get_payload(decode=True)
                        else:
                            datos[nombre] = parte.get_payload(decode=True).decode()
                else:
                    from urllib.parse import parse_qs
                    datos = {k: v[0] for k, v in parse_qs(self.rfile.read(largo).decode()).items()}
                if m.group(1) != "TOKEN-PRUEBA":
                    return self._enviar(401, {"ok": False, "description": "Unauthorized"})
                if m.group(2) == "getUpdates":
                    off = int(datos.get("offset") or 0)
                    return self._enviar(200, {"ok": True, "result": [u for u in estado.updates if u["update_id"] >= off]})
                estado.telegram.append((m.group(2), datos, archivos))
                return self._enviar(200, {"ok": True, "result": {"message_id": len(estado.telegram)}})
            self._enviar(404, {"error": "no existe"})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
