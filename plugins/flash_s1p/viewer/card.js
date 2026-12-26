/* SPDX-License-Identifier: GPL-2.0-only */
/* Card preflight works on explicitly selected in-memory copies only. */
"use strict";
function makeCardCheck(sft,expected) {
  const coreName="S1_DK.BIN", listName="S1_PLUG.LST", plugin="FLASH.S1P";
  const arena=0xe50000, slotSize=65536, ownSlot=5, base=arena+ownSlot*slotSize;
  const latest=5, first=3;
  const check=(ok,msg)=>{if (!ok) throw new Error(msg);};
  const hex=bytes=>Array.from(bytes,n=>n.toString(16).padStart(2,"0")).join("");
  async function digest(bytes) {
    check(globalThis.crypto?.subtle,"浏览器不支持本地 SHA-256。请用新版 Chrome 或 Edge 在本机打开。");
    return hex(new Uint8Array(await globalThis.crypto.subtle.digest("SHA-256",bytes)));
  }
  function parseListing(input) {
    check(input.length<=511, "清单超过加载器的 511 字节读取上限。");
    const raw=String.fromCharCode(...input);
    check(!raw.includes("\0") && !/\r(?!\n)/.test(raw), "请使用 LF 或 CRLF 的纯文本清单。");
    const files=[];
    for (const line of raw.split(/\r?\n/)) {
      const item=line.split("#",1)[0].replace(/^[\t ]+|[\t ]+$/g,"");
      if (!item) continue;
      check(/^[a-z0-9_-]{1,8}\.s1p$/i.test(item), "清单条目需为 8.3 插件文件名，首行也请检查 BOM。");
      const name=item.toUpperCase();
      check(!files.includes(name), "清单包含重复项 "+name);
      files.push(name);
    }
    check(files.length<=16,"清单超出 16 个插件槽。");
    return files;
  }
  function append(input) {
    const suffix=new TextEncoder().encode((input.length && input[input.length-1]!==10 ? "\r\n":"")+plugin+"\r\n");
    const out=new Uint8Array(input.length+suffix.length);
    out.set(input); out.set(suffix,input.length);
    check(out.length<=511,"合并后超过 511 字节，请先缩短注释。");
    return out;
  }
  async function inspectImage(name,data,core) {
    const need=(pass,message)=>check(pass,name+"　"+message);
    need(data.length>=66,"文件过短。");
    const view=new DataView(data.buffer,data.byteOffset,data.length);
    const u=off=>view.getUint32(off,true);
    const minor=view.getUint16(6,true);
    need(u(0)===(core?0x4b443153:0x4c503153) && view.getUint16(4,true)===2 && !u(28),
      "格式、ABI 主版本或标志不支持。");
    const addr=u(8), entry=u(12), size=u(16), span=u(20)+size;
    const slot=(addr-arena)/slotSize;
    need(core ? addr===0xe00000 : Number.isInteger(slot)&&slot>=0&&slot<16, "装载位置无效。");
    need(size+64===data.length && span<=(core?262144:65536) && entry>=addr &&
        entry<addr+size && (entry&1),"长度、预留空间或入口错误。");
    const payload=data.subarray(64);
    need(sft.crc32(payload)===u(24) && (await digest(payload))===hex(data.subarray(32,64)),
      "CRC 或 SHA-256 校验失败。");
    if (core) {
      // Some pinned builds declare the ABI floor in their file header while
      // the embedded runtime marker states the service table they expose.
      const markers=Array.from(new TextDecoder("latin1").decode(payload)
        .matchAll(/LUTISTA_CORE_(\d+)_(\d+)\x00/g));
      need(markers.length===1 && markers[0][1]==="2" && /^[45]$/.test(markers[0][2]) &&
           minor>=first && minor<=Number(markers[0][2]),
        "需要唯一的 Core 2.5 标记（2.4 仅供升级对照），且文件头 ABI 必须一致。");
      return {name,minor,slot,span,runtime:Number(markers[0][2])};
    } else need(minor<=latest, "插件声明的 ABI 高于 2.5。");
    if (name===plugin) {
      need(addr===base && (await digest(data))===expected,"与此发行包不一致，请先核对已有 FLASH 和备份。");
    }
    return {name,minor,slot,span};
  }
  async function inspect(files) {
    const map=new Map();
    for (const file of files) {
      const name=file.name.toUpperCase();
      if (![coreName,listName].includes(name) && !name.endsWith(".S1P")) continue;
      check(!map.has(name),"选中了多个同名文件 "+name);
      map.set(name,file);
    }
    const bytes=async name=>{
      check(map.has(name),"缺少 "+name+"，请从同一张卡选择清单和所列文件。");
      const f=map.get(name);
      check(f.size<=(name===listName?511:name===coreName?262208:65600),name+"　文件过大。");
      return new Uint8Array(await f.arrayBuffer());
    };
    const list=await bytes(listName), names=parseListing(list);
    const core=await inspectImage(coreName,await bytes(coreName),true);
    const slots=new Map(), images=[];
    for (const name of names) {
      const img=await inspectImage(name,await bytes(name),false);
      check(img.minor<=core.runtime,name+"　所需 ABI 高于当前 Core。");
      check(!slots.has(img.slot),"槽 "+img.slot+" 重复，涉及 "+slots.get(img.slot)+" 和 "+name);
      slots.set(img.slot,name);
      images.push(img);
    }
    const installed=names.includes(plugin);
    if (!installed) {
      check(!slots.has(ownSlot),"槽 "+ownSlot+" 已被 "+slots.get(ownSlot)+" 占用，请勿覆盖。");
      check(names.length<16,"插件槽已满。");
      if (map.has(plugin)) await inspectImage(plugin,await bytes(plugin),false);
    }
    const result=installed || core.runtime!==latest ? null : append(list);
    const warnings=[];
    if (names.length>=12) warnings.push("当前已列出至少 12 个插件，需核对 Core 的 12 个菜单名额。");
    if (names.includes("BACKUP.S1P"))
      warnings.push("上游 BACKUP 启动时会尝试导出机身校准数据到 S1_BAK.BIN。首次测试建议另用仅含 FLASH 的测试卡。");
    if (names.includes("REMOTE.S1P"))
      warnings.push("本页不检查 S1_WEB.ELF。复核包请另用随包 CHECK.html 核对 REMOTE 与 ELF 是否配套。");
    return {core,images,installed,result,pluginPresent:map.has(plugin),warning:warnings.join(" ")};
  }
  return {inspect,parseListing,inspectImage};
}
if (typeof module!=="undefined") module.exports=makeCardCheck;
