/* SPDX-License-Identifier: GPL-2.0-only */
/* Shared by the offline viewer and Node tests. No DOM or filesystem access. */
"use strict";
const SFT = (() => {
  const tags = ["未指定", "A 无引闪", "B 单触点", "C 多触点", "D 全组"];
  const kinds = ["", "按下", "松开", "主图候选", "预处理", "小图", "无效回调", "观察起点", "字段变化", "观察结束"];
  const reasons = ["未开启", "已采样", "缓存区跳过", "布局不适用", "越界跳过"];
  const masks = [[0,0], [0x100,0x200], [0x200,0x800]];
  const problems = ["记录已满", "时钟异常", "尺寸改变", "无效照片回调",
                    "按键顺序异常", "停止时未松开", "照片格调改变", "观察时模式改变"];
  const maxBytes = 80 + 512 * 32 + 4;
  const diff = (a,b) => (a-b) >>> 0;
  function need(pass,msg) { if (!pass) throw new Error(msg); }
  function crc32(data) {
    let n = 0xffffffff;
    for (const x of data) {
      n ^= x;
      for (let j=0; j<8; j++) n = (n>>>1) ^ (n&1 ? 0xedb88320 : 0);
    }
    return (n ^ 0xffffffff) >>> 0;
  }
  function parse(raw) {
    const data = raw instanceof Uint8Array ? raw : new Uint8Array(raw);
    const len = data.byteLength;
    need(len >= 116 && len <= maxBytes, "文件大小不符或记录不完整");
    const dv = new DataView(data.buffer, data.byteOffset, len);
    const u = off => dv.getUint32(off,true);
    need(u(0)===0x31544653 && u(4)===1 && u(8)===80 && u(12)===32, "仅支持 FLASH 的 SFT1 文件");
    const crc = u(len-4);
    need(crc32(data.subarray(0,len-4))===crc,"CRC 校验失败，请重新拷贝或导出");
    const [session,tag,map,pace,begin,beginUI,end,endUI,count,flags,dropped,hz,build,abi,opts,reserved] =
      Array.from({length:16}, (_,i)=>u(16+i*4));
    need(count && count<=512 && len===84+count*32, "事件数量与文件长度不符");
    need(session && tag<=4 && map<=2 && flags<=255 && opts<=15 && (!(opts&12) || map) && reserved===0 &&
         hz===1000 && build && (abi>>>16)===2 && (abi&65535)>=3 && ((abi&65535)>=4 || (!map && !(opts&13))), "文件头参数无效");
    need((!pace || (pace>=100 && pace<=10000)) && (!(opts&1) || (map && pace)) &&
         (!dropped || count===512), "间隔或丢失标志异常");
    const [half,full] = masks[map];
    const elapsed = diff(end,begin), durationUI = diff(endUI,beginUI);
    let found = dropped ? 1 : 0;
    let down = false, last = 0, halfAt = null, halfGap = null, hold = null;
    if (!elapsed || !durationUI || elapsed>=0x80000000 || durationUI>=0x80000000) found |= 2;
    const rows = [], shots = [], presses = [];
    let probe = null;
    for (let i=0; i<count; i++) {
      const off = 80 + i*32;
      const [tick,ui,kind,a,b,c,y,profile] = Array.from({length:8}, (_,j)=>u(off+4*j));
      const t = diff(tick,begin);
      const row = {t,tick,ui,kind,a,b,c,y,profile,mean:null,low:null,high:null};
      need(t>=last && kind>=1 && kind<=9, "事件顺序或类型错误");
      last = t;
      if (t>elapsed || diff(ui,beginUI)>durationUI) found |= 2;
      if (kind<=2) {
        need((abi&65535)>=4 && [0x100,0x200,0x800].includes(a) && !((b|c)&~0xb00) && !y && !profile &&
          (kind===1 ? ((a&b)&&(a&c)) : !(a&b)), "按键事件格式错误");
        if (a===half) {
          halfAt = kind===1 ? (halfAt??t) : null;
        }
        if (a===full) {
          if ((kind===1)===down || (kind===1 && !(b&half))) found |= 16;
          down = kind===1;
          if (down) {
            if (!presses.length && halfAt!==null && t>halfAt) halfGap=t-halfAt;
            presses.push(row);
          } else if (presses.length===1 && t>presses[0].t) hold=t-presses[0].t;
        }
      } else if (kind>=7) {
        need((opts&4) && presses.length && profile<=65535, "未启用观察或缺少全按事件");
        if (kind===7) {
          need(!probe && !b && diff(c,begin)<=t && diff(y,beginUI)<=diff(ui,beginUI),"观察起点错误");
          probe={mode:profile,changes:[],last:a,start:t,reads:null,max:null,range:null};
        } else {
          need(probe && probe.reads===null,"观察顺序错误");
          if (profile!==probe.mode) found|=128;
          if (kind===8) {
            need(a===probe.last && a!==b,"变化前后字段矛盾");
            if (diff(c,begin)>t || diff(y,beginUI)>diff(ui,beginUI)) found|=2;
            probe.last=b;
            probe.changes.push([diff(c,presses[0].tick),diff(tick,presses[0].tick)]);
          } else {
            need(a===probe.last && b>probe.changes.length && b<=1024,"观察次数或终值无效");
            probe.reads=b;
            probe.max=c;
            if (y===0xffffffff) found|=128;
          }
        }
      } else {
        need(profile<=255 && !(c&0xf0), "照片参数格式错误");
        if (kind !== 6) {
          const slices = c>>>24;
          need(a>0 && a<=8192 && !(a&1) && b>0 && b<=6144 && slices>=1 && slices<=8 &&
               kind===((c&6) ? 4 : (a*b<4000000 ? 5 : 3)), "照片分类不一致");
        } else found |= 8;
        if (kind===3 && (opts&2)) {
          const status = y>>>24;
          need(status>=1 && status<=4 && (status===1 || !(y&0xffffff)), "亮度状态无效");
          if (status===1) {
            row.low = (y>>>8)&255;
            row.high = (y>>>16)&255;
            row.mean = y&255;
            need(row.low+row.high<=64, "超过 64 个亮度采样点");
          }
        } else need(!y, "意外的采样数据");
        if (kind===3) {
          if (shots.length) {
            if (a!==shots[0].a || b!==shots[0].b) found |= 4;
            if (profile!==shots[0].profile) found |= 64;
          }
          shots.push(row);
        }
      }
      rows.push(row);
    }
    if (down) found |= 32;
    if (presses.length!==1 || flags) halfGap=hold=null;
    if (probe && !dropped) need(probe.reads!==null, "缺少观察结束事件");
    if (probe && probe.changes.length && probe.reads>=2 && !flags && presses.length===1) {
      const [lo,hi]=probe.changes[0];
      if (lo<=hi && hi<0x80000000) probe.range=[lo,hi];
    }
    need(found===flags, "记录标志与事件不符");
    const warnings = problems.filter((_,i)=>flags & (1<<i));
    const span = (a,b) => a && b && a.t>b.t && a.t-b.t<0x80000000 ? a.t-b.t : null;
    let delta = [null,null,null];
    if (!(flags & 207)) {
      if (!flags && presses.length===1) delta[0] = span(shots[0],presses[0]);
      delta[1] = span(shots[1],shots[0]);
      delta[2] = span(shots[2],shots[1]);
    }
    if ((opts&4) && !probe) warnings.push("缺少观察起点");
    if (!map) warnings.push("快门未校准");
    else if (presses.length!==1) warnings.push("全按次数不为 1");
    if (shots.length!==3) warnings.push("主图候选数不为 3");
    if (!warnings.length && delta.includes(null)) warnings.push("相同刻度或事件顺序不符");
    const sample = shots.slice(0,3).map(r=>r.mean);
    const threeY = !(flags&77) && shots.length===3 && !sample.includes(null);
    const yChange = threeY ? [sample[1]-sample[0],sample[2]-sample[0]] : null;
    return {session,tag,map,half,full,pace,begin,beginUI,end,endUI,count,flags,dropped,
      hz,build,abi,opts,elapsed,crc:crc.toString(16).padStart(8,"0"),rows,shots,presses,
      delta,warnings,sample,yChange,probe,halfGap,hold};
  }

  function compare(a,b) {
    if (a.tag!==1 || b.tag!==2 || a.warnings.length || b.warnings.length ||
        a.map!==b.map || a.pace!==b.pace || a.opts!==b.opts ||
        a.abi!==b.abi || a.build!==b.build || a.probe?.mode!==b.probe?.mode || a.shots[0].a!==b.shots[0].a ||
        a.shots[0].b!==b.shots[0].b || a.shots[0].profile!==b.shots[0].profile) return null;
    return b.delta.map((d,i)=>d-a.delta[i]);
  }

  function csv(s,synthetic=false) {
    const header = "synthetic,session,tag,map,pace_ms,options,flags,elapsed_tk,tick,ui,kind,a,b,c,y,profile,mean,low,high";
    const lines = s.rows.map(r=>[Number(synthetic),s.session,s.tag,s.map,s.pace,s.opts,s.flags,
      r.t,r.tick,r.ui,r.kind,r.a,r.b,r.c,r.y,r.profile,r.mean,r.low,r.high].join(","));
    return [header,...lines,""].join("\r\n");
  }
  return {tags,kinds,masks,reasons,maxBytes,parse,compare,csv,crc32};
})();
if (typeof module!=="undefined") module.exports = SFT;
