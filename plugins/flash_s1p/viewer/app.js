/* SPDX-License-Identifier: GPL-2.0-only */
"use strict";
const el = id => document.getElementById(id);
let logs = [], selected = 0, demoMode = false, photos = [], job = 0;
const names = ["全按到首个候选", "候选 1 → 2", "候选 2 → 3"];
const hx = n => "0x"+n.toString(16).toUpperCase();
const signed = n => n===null ? "—" : (n>=0 ? "+" : "−")+Math.abs(n);
const esc = str => String(str).replaceAll("&","&amp;").replaceAll("<","&lt;")
  .replaceAll(">","&gt;").replaceAll('"',"&quot;").replaceAll("'","&#39;");
function message(str="") {
  el("alert").textContent = str;
  el("alert").hidden = !str;
}
function tab(photo,card=false) {
  message();
  el("jpg").hidden = !photo;
  el("logs").hidden = photo || card;
  el("card").hidden = !card;
  el("jpgTab").setAttribute("aria-pressed",String(photo));
  el("cardTab").setAttribute("aria-pressed",String(card));
  el("logsTab").setAttribute("aria-pressed",String(!photo && !card));
}
function addFile(name,bytes) {
  const parsed = SFT.parse(bytes);
  if (logs.some(s=>s.crc===parsed.crc && s.session===parsed.session))
    throw Error("记录已导入");
  if (logs.length>=100) throw Error("最多同时查看 100 份记录");
  logs.push({...parsed,name,ref:-1,filter:"all"});
  selected = logs.length-1;
}
function clearLogs() {
  job++;
  selected=0;
  logs=[];
  demoMode=false;
  message();
  paint();
}
async function loadFiles(files) {
  if (!files.length) return;
  if (demoMode) clearLogs();
  const token = ++job, errors=[];
  if (files.length>100) return message("一次最多导入 100 份记录。");
  for (const file of files) {
    try {
      if (!file.size || file.size>SFT.maxBytes) throw Error("文件大小不符合 SFT1");
      const data = await file.arrayBuffer();
      if (job!==token) return;
      addFile(file.name,data);
    } catch (e) { errors.push(file.name+"　"+e.message); }
  }
  if (job!==token) return;
  paint();
  message(errors.join("　/　"));
}
function loadDemo() {
  if (logs.length && !demoMode) {
    message("请先清空已导入的记录，避免将演示与实测混在一起。");
    return;
  }
  clearLogs();
  for (const [i,bytes] of simulated.entries()) {
    addFile(["模拟 A.SFT","模拟 B.SFT"][i],Uint8Array.from(atob(bytes), c=>c.charCodeAt(0)));
  }
  demoMode=true;
  logs[1].ref=0;
  paint();
}
function download(name,txt,type) {
  const url=URL.createObjectURL(new Blob([txt],{type}));
  const a=document.createElement("a");
  a.href=url; a.download=name; document.body.append(a); a.click(); a.remove();
  setTimeout(()=>URL.revokeObjectURL(url),10000);
}
function paint() {
  el("workspace").hidden = !logs.length;
  el("empty").hidden = !!logs.length;
  el("listTitle").textContent=(demoMode ? "模拟演示" : "拍摄记录")+" · "+logs.length;
  el("list").replaceChildren();
  el("detail").replaceChildren();
  logs.forEach((s,i)=>{
    const btn=document.createElement("button");
    btn.className="record"; btn.title=s.name;
    btn.setAttribute("aria-pressed",String(selected===i));
    btn.innerHTML=esc(SFT.tags[s.tag])+"<small>"+esc(s.name)+"</small>";
    btn.onclick=()=>{selected=i;paint();};
    el("list").append(btn);
  });
  if (logs.length) {
    const list=el("list"), active=list.children[selected];
    if (active.offsetLeft+active.offsetWidth>list.offsetLeft+list.clientWidth+list.scrollLeft)
      list.scrollLeft=active.offsetLeft-list.offsetLeft;
    if (active.offsetLeft-list.offsetLeft<list.scrollLeft)
      list.scrollLeft=active.offsetLeft-list.offsetLeft;
    detail(logs[selected]);
  }
}
function track(w,extra="") {
  return '<div class="track '+extra+'"><i style="width:'+Math.min(100,w)+'%"></i></div>';
}
function detail(s) {
  const a = logs[s.ref];
  const cmp = a ? SFT.compare(a,s) : null;
  const max = Math.max(...s.delta,...(cmp ? a.delta : []),1);
  const refs=logs.map((l,i)=>l.tag===1 ?
    '<option value="'+i+'" '+(s.ref===i?'selected':'')+'>'+esc(l.name)+'</option>':"").join("");
  const why = s.warnings.length ? '<p class="warn">'+s.warnings.join("　·　")+'</p>' : "";
  const prompt = s.tag===2 ?
    '<div class="row split"><label for="ref">对照 A</label><select id="ref">'+
    '<option value="-1">请指定同条件的 A 记录</option>'+refs+'</select></div>'+
    (a && !cmp ? '<p class="warn">无法配对。请核对记录检查结果、快门校准、照片格调、尺寸、版本、采样和间隔设置。</p>' : "") : "";
  const cells = s.delta.map((d,i)=>
    '<div class="metric"><small>'+names[i]+'</small><span class="num">'+(d??"—")+
    ' <small>TK</small></span>'+track(d===null?0:100*d/max)+
    (cmp ? track(100*a.delta[i]/max,"baseline")+'<div class="delta">B − A　'+signed(cmp[i])+
        '　<small>A '+a.delta[i]+'</small></div>' : "")+'</div>').join("");
  const first=s.shots[0], count=n=>s.rows.filter(r=>r.kind===n).length;
  const info=[
    s.map ? "半按 / 全按　"+hx(s.half)+" / "+hx(s.full) : "按键未校准",
    s.pace ? "提示起点　"+(s.opts&1 ? "全按 " : "JPEG ")+s.pace+" ms" : "提示关闭",
    (s.opts&8) ? "静默停录已启用" : "手动停录",
    "半按准备 "+(s.halfGap??"—")+" TK　全按持续 "+(s.hold??"—")+" TK",
    first ? first.a+" × "+first.b+"　格调 "+first.profile : "无主图候选",
    "CRC　"+s.crc
  ];
  el("detail").innerHTML=
    '<section class="panel"><div class="row"><div class="items"><h2>'+SFT.tags[s.tag]+'</h2>'+
    (demoMode?'<span class="badge demo">模拟数据 · 非实拍</span>':"")+
    '<span class="badge">校验通过</span></div><button id="csv" class="link">导出事件 CSV ↓</button></div>'+
    '<p class="summary">主图候选 <b>'+s.shots.length+'</b>　预处理 <b>'+count(4)+
    '</b>　小图 <b>'+count(5)+'</b>　全按 <b>'+(s.map?s.presses.length:"—")+'</b></p>'+
    why+prompt+'<div class="grid">'+cells+'</div>'+
    '<p class="tiny">'+(cmp?'深绿色为 B，灰绿色为 A。正值表示 B 用时更长。':'仅显示前三个主图候选的时间差。')+
    ' 数值为机内处理刻度。</p><div class="split"><small>'+info.join("　·　")+'</small></div></section>'+
    probePanel(s)+lumaPanel(s)+
    '<section class="panel"><div class="row"><h3>事件明细 · <span id="nShown"></span>'+s.count+'</h3>'+
    '<select id="filter" aria-label="筛选事件"><option value="all">全部事件</option>'+
    '<option value="keys">按键</option><option value="main">主图候选</option>'+
    '<option value="other">其他回调</option><option value="probe">快门观察</option></select></div>'+
    '<div class="scroller"><table><thead><tr><th>相对 TK</th><th>事件</th><th>按键 / 尺寸</th><th>详情</th>'+
    '<th>UI 刻度</th></tr></thead><tbody id="rows"></tbody></table></div></section>';
  el("csv").onclick=()=>download((demoMode?"SIM-":"")+"FLASH-"+s.crc+".csv",SFT.csv(s,demoMode),"text/csv");
  if (el("ref")) el("ref").onchange=ev=>{s.ref=Number(ev.target.value);detail(s);};
  el("filter").value=s.filter;
  el("filter").onchange=ev=>{s.filter=ev.target.value;events(s);};
  events(s);
}
function probePanel(s) {
  if (!(s.opts&4)) return "";
  const p=s.probe;
  if (!p) return '<section class="panel"><h3>快门事件观察</h3><p>本次没有记录符合条件的物理全按。</p></section>';
  const word=p.range ? p.range.join(" 至 ")+" TK" :
    p.reads>=2 && !p.changes.length && !s.flags ? "未观察到变化" : "数据不足或异常";
  const focus=({3:"MF",4:"AF-S",5:"AF-C",6:"AF-F"})[p.mode&255] ?? "F"+(p.mode&255);
  return '<section class="panel"><h3>快门事件观察</h3><div class="row summary">'+
    '<b>全按后首个可见变化　'+word+'</b><span>'+focus+' / 驱动码 D'+(p.mode>>>8)+'</span></div>'+
    '<p class="summary">读取 '+(p.reads??"—")+' 次，读到 '+p.changes.length+' 次变化。最长采样间隔 '+
    (p.reads>=2 ? p.max : "—")+' TK。</p>'+
    '<p class="tiny split">共享字段可能在两次读取之间变化后又恢复。区间只界定首次读到差异的两次观察，不能推算曝光或快门响应。</p></section>';
}
function lumaPanel(s) {
  const card = (r,i) =>
    '<div class="metric"><small>候选 '+(i+1)+'</small><span class="num">'+(r.mean??"—")+
    '</span>'+track(100*(r.mean??0)/255)+'<small class="delta">'+
    (r.mean===null ? SFT.reasons[r.y>>>24] : (i===0?"首张参考":
     s.yChange ? "相对首张　"+signed(s.yChange[i-1]) : "仅显示单次采样"))+'</small></div>';
  let text='记录时未开启取样。可用「三张照片」页对比原片。';
  if (s.opts&2) text=s.shots.length?
    "画面中央 8 × 8 点的平均 Y 值，范围 0 至 255。数值下降仅表示取样区域变暗。":
    "未收到可采样的主图候选。";
  const extremes=s.shots.slice(0,3).some(r=>r.low>=16 || r.high>=16);
  return '<section class="panel"><h3>连拍亮度 · 机内 Y</h3>'+
    (s.shots.length && (s.opts&2) ? '<div class="grid">'+s.shots.slice(0,3).map(card).join("")+'</div>':"")+
    '<p class="summary">'+text+'</p>'+(extremes?
    '<p class="warn">部分画面至少四分之一的样点很暗或很亮，请核对原片。</p>':"")+'</section>';
}
function events(s) {
  const rows = s.rows.filter(r=>s.filter==="all" || (s.filter==="keys" ? r.kind<=2 :
    s.filter==="main" ? r.kind===3 : s.filter==="probe" ? r.kind>=7 : r.kind>3 && r.kind<=6));
  el("nShown").textContent=rows.length===s.count?"":rows.length+" / ";
  el("rows").innerHTML=rows.map(r=>{
    const key=r.kind<=2;
    const label=r.kind===7 ? hx(r.a) : r.kind===8 ? hx(r.a)+" → "+hx(r.b) :
        r.kind===9 ? r.b+" 次" : key?(r.a===s.full?"全按 ":r.a===s.half?"半按 ":"")+hx(r.a):r.a+" × "+r.b;
    const detail=r.kind===7 ? "全按后基准" : r.kind===8 ? "上次读取 TK "+((r.c-s.begin)>>>0) :
        r.kind===9 ? "最大间隔 "+r.c+" TK" : key?"按住 "+hx(r.b)+"　触发 "+hx(r.c):
        (r.c&1?"NV16":"NV12")+"　CH"+((r.c>>>3)&1)+(r.mean===null?"":"　Y "+r.mean);
    return "<tr><td>"+r.t+"</td><td>"+SFT.kinds[r.kind]+"</td><td>"+label+"</td><td>"+detail+
      "</td><td>"+r.ui+"</td></tr>";
  }).join("") || '<tr><td colspan="5">未找到符合条件的事件</td></tr>';
}

function photoView() {
  el("clearJpg").hidden=!photos.length;
  const area=el("photoArea");
  if (!photos.length) {
    area.innerHTML='<div class="empty"><h2>拖入同一组的三张 JPEG</h2>'+
      '<p>按文件名排序，可手动调整先后。照片只在这台电脑上读取。<br>使用固定构图，尽量让被摄体覆盖画面中心。</p></div>';
    return;
  }
  area.innerHTML='<p class="summary">请核对顺序。改变首张时，另外两张的差值也会更新。</p><br>'+
    '<div class="photos">'+photos.map((p,i)=>{
      const landscape=p.ratio>=4/3;
      const size=landscape ? "width:100%;height:"+(400/3/p.ratio)+"%" :
        "height:100%;width:"+(75*p.ratio)+"%";
      return '<div class="panel"><div class="preview"><div style="'+size+'">'+
        '<img alt="第 '+(i+1)+' 张照片" src="'+p.url+'"></div></div>'+
        '<strong class="clip">'+(i+1)+'　'+esc(p.name)+'</strong>'+
        '<div class="row"><span class="num">'+p.mean+'</span>'+
        '<span class="delta">'+(i?"相对首张　"+signed(p.mean-photos[0].mean):"首张参考")+'</span></div>'+
        track(100*p.mean/255)+'<div class="row">'+
        (i?'<button class="link move" data-i="'+i+'" data-step="-1">← 提前</button>':'<span></span>')+
        (i<2?'<button class="link move" data-i="'+i+'" data-step="1">移后 →</button>':'')+
        '</div></div>';
    }).join("")+'</div>';
  area.querySelectorAll(".move").forEach(btn=>btn.onclick=()=>{
    const i=Number(btn.dataset.i),j=i+Number(btn.dataset.step);
    [photos[i],photos[j]]=[photos[j],photos[i]];
    photoView();
  });
}

async function photo(file) {
  if (!file.size || file.size>60*1024*1024) throw Error("每张 JPEG 须小于等于 60 MB");
  const head=new Uint8Array(await file.slice(0,3).arrayBuffer());
  if (head[0]!==255 || head[1]!==216 || head[2]!==255 ||
      !/\.jpe?g$/i.test(file.name)) throw Error("请使用 JPEG 照片");
  const url=URL.createObjectURL(file);
  const img=new Image();
  try {
    img.src=url;
    await img.decode();
    const w=img.naturalWidth, h=img.naturalHeight, ratio=w/h;
    if (w<32 || h<32 || w*h>100000000) throw Error("不支持此分辨率");
    const canvas=document.createElement("canvas");
    canvas.width=canvas.height=8;
    const ctx=canvas.getContext("2d",{willReadFrequently:true});
    ctx.imageSmoothingQuality="high";
    ctx.drawImage(img,w*3/8,h*3/8,w/4,h/4,0,0,8,8);
    const px=ctx.getImageData(0,0,8,8).data;
    let sum=0;
    for (let i=0;i<px.length;i+=4) sum+=px[i]*54+px[i+1]*183+px[i+2]*19;
    const scale=Math.min(1,880/Math.max(w,h));
    canvas.width=Math.max(1,Math.round(w*scale));
    canvas.height=Math.max(1,Math.round(h*scale));
    ctx.drawImage(img,0,0,canvas.width,canvas.height);
    return {name:file.name,mean:Math.round(sum/16384),ratio,url:canvas.toDataURL("image/jpeg",.88)};
  } finally {
    img.src="";
    URL.revokeObjectURL(url);
  }
}
let photoTask=0;
async function loadPhotos(files) {
  if (!files.length) return;
  if (files.length!==3) {
    message("请一次选择三张同组 JPEG。");
    return;
  }
  const token=++photoTask;
  message();
  el("chooseJpg").disabled=true;
  el("photoArea").textContent="正在读取这组三张照片…";
  try {
    const group=[];
    for (const f of [...files].sort((a,b)=>a.name.localeCompare(b.name,"zh-CN",{numeric:true}))) {
      if (token!==photoTask) return;
      group.push(await photo(f));
    }
    if (token===photoTask) photos=group;
  } catch (e) {
    if (token===photoTask) message("未替换照片组。"+e.message);
  } finally {
    if (token===photoTask) {
      el("chooseJpg").disabled=false;
      photoView();
    }
  }
}
const cardCheck=makeCardCheck(SFT,expected);
let cardTask=0;
async function loadCard(files) {
  if (!files.length) return;
  const id=++cardTask;
  message();
  const out=el("cardStatus");
  out.textContent="正在检查…";
  try {
    const report=await cardCheck.inspect(files);
    if (id!==cardTask) return;
    const rows=report.images.map(p=>"<tr><td>"+esc(p.name)+"</td><td>"+p.slot+
      "</td><td>"+p.span+" B</td><td>2."+p.minor+"</td></tr>").join("");
    const status=report.core.runtime===4?"仅供升级对照，未生成清单":report.installed?"已列入当前版本，无需合并":
         "未发现槽位冲突，可生成合并清单";
    out.innerHTML='<p class="summary"><b>'+status+'</b>　<span class="badge">Core 2.'+report.core.runtime+' 标记</span></p>'+
      (report.core.runtime===4?'<p class="warn">请先核实 Core 2.5 测试环境，再检查清单。</p>':"")+
      (rows ? '<div class="scroller"><table><thead><tr><th>原清单</th><th>槽位</th>'+
      '<th>装载大小</th><th>文件 ABI</th></tr></thead><tbody>'+rows+'</tbody></table></div>':"")+
      (report.warning?'<p class="warn">'+report.warning+'</p>':"")+
      (report.result?'<div class="actions"><button class="primary" id="saveList">下载合并清单 ↓</button>'+
      '<small>保留原有条目，在末尾添加 FLASH.S1P。共 '+report.result.length+' 字节。</small></div>':"");
    if (report.result) el("saveList").onclick=()=>download("S1_PLUG.LST",report.result,"application/octet-stream");
  } catch (e) {
    if (id!==cardTask) return;
    out.innerHTML='<p class="warn">未生成清单。'+esc(e.message)+'</p>';
  }
}

function input(name,btn,handler) {
  el(btn).onclick=()=>el(name).click();
  el(name).onchange=e=>{
    const files=Array.from(e.target.files);
    e.target.value="";
    handler(files);
  };
}
el("expected").textContent=expected;
el("cardTab").onclick=()=>tab(false,true);
el("logsTab").onclick=()=>tab(false);
el("jpgTab").onclick=el("noLog").onclick=()=>tab(true);
el("clear").onclick=clearLogs;
el("clearJpg").onclick=()=>{
  photoTask++;
  photos=[];
  el("chooseJpg").disabled=false;
  message();
  photoView();
};
el("demo").onclick=loadDemo;
input("cardFiles","chooseCard",loadCard);
input("files","choose",loadFiles);
input("photos","chooseJpg",loadPhotos);
document.addEventListener("dragover",e=>{
  e.preventDefault();
  document.body.classList.add("drag");
});
document.addEventListener("dragleave",e=>{
  if (!e.relatedTarget) document.body.classList.remove("drag");
});
document.addEventListener("drop",e=>{
  e.preventDefault();
  document.body.classList.remove("drag");
  const files=Array.from(e.dataTransfer.files);
  if (!files.length) return;
  if (files.some(f=>/\.(lst|bin|s1p)$/i.test(f.name))) {
    tab(false,true);
    loadCard(files);
    return;
  }
  const jpg=files.every(f=>/\.jpe?g$/i.test(f.name));
  tab(jpg);
  if (jpg) loadPhotos(files);
  else loadFiles(files);
});
photoView();
paint();
