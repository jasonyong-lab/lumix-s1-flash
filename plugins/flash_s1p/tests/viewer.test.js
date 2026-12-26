/* SPDX-License-Identifier: GPL-2.0-only */
"use strict";
const fs=require("node:fs");
const assert=require("node:assert/strict");
const {test}=require("node:test");
const {createHash}=require("node:crypto");
const path=require("node:path");
const sft=require("../viewer/sft.js");
const makeCardCheck=require("../viewer/card.js");
const read=name=>fs.readFileSync(path.join(__dirname,"../build",name));
const a=read("simulated-A.SFT"),b=read("simulated-B.SFT");
const flash=read("FLASH.S1P");
const sha=data=>createHash("sha256").update(data).digest();
const card=makeCardCheck(sft,sha(flash).toString("hex"));
const pair=()=>[sft.parse(a),sft.parse(b)];
const img=(name,data)=>new File([data],name);
function change(src,words) {
  const copy=Buffer.from(src);
  for (const [k,v] of Object.entries(words)) copy.writeUInt32LE(v>>>0,Number(k)*4);
  copy.writeUInt32LE(sft.crc32(copy.subarray(0,-4)),copy.length-4);
  return copy;
}

test("Real ARM export matches native review and CSV", ()=>{
  const [x,y]=pair();
  assert.deepEqual(x.delta,[132,185,190]);
  assert.deepEqual(y.delta,[155,215,187]);
  assert.deepEqual(y.yChange,[-6,-87]);
  assert.deepEqual(sft.compare(x,y),[23,30,-3]);
  assert.equal(sft.compare(y,x),null);
  assert.equal(sft.csv(y,true).trimEnd().split("\r\n").length,9);
  assert(sft.csv(x,true).includes("\r\n1,1,1,1,"));
  assert.equal(sft.crc32(Buffer.from("123456789")),0xcbf43926);
  const container=Buffer.concat([Buffer.from("X"),a]);
  assert.equal(sft.parse(container.subarray(1)).crc,x.crc);
});

test("Every single-byte corruption and every truncation is rejected",()=>{
  for (let i=0; i<a.length; ++i) {
    const data=Buffer.from(a);
    data[i]^=1;
    assert.throws(()=>sft.parse(data));
    assert.throws(()=>sft.parse(a.subarray(0,i)));
  }
  assert.throws(()=>sft.parse(Buffer.concat([a,Buffer.alloc(1)])));
  assert.throws(()=>sft.parse(Buffer.alloc(16469)));
});

test("Malformed but checksum-consistent input",()=>{
  for (const words of [
    {0:1},{1:2},{2:72},{3:28},{4:0},{5:5},{6:3},{7:99},{10:0},{12:513},
    {13:128},{14:1},{15:998},{16:0},{17:0x20003},{18:4},{19:9},
    {22:10},{23:0x900},{24:0},{25:0},{26:1},{27:1},{28:0},
    {38:3},{39:6001},{40:8000},{41:0},{43:256},{50:0x0100ff00},{50:0x10000001}
  ]) assert.throws(()=>sft.parse(change(a,words)),undefined,JSON.stringify(words));
});

test("Time wrapping, invalid flags and profile mismatches",()=>{
  const [x,y]=pair();
  const offset=0xffffffff-x.begin-420;
  const shift={8:x.begin+offset,10:x.end+offset};
  x.rows.forEach((r,i)=>{shift[20+8*i]=r.tick+offset;});
  assert.deepEqual(sft.parse(change(a,shift)).delta,x.delta);
  const unmapped=sft.parse(change(a,{6:0}));
  assert.deepEqual(unmapped.delta,[null,185,190]);
  assert.equal(sft.compare(unmapped,y),null);
  const badClock=sft.parse(change(a,{10:x.begin,13:2}));
  assert.deepEqual(badClock.delta,[null,null,null]);
  const mismatch=sft.parse(change(a,{51:2,13:64}));
  assert.equal(sft.compare(mismatch,y),null);
  assert.equal(mismatch.yChange,null);
  assert.equal(sft.compare(sft.parse(change(a,{7:500})),y),null);
  assert.throws(()=>sft.parse(change(a,{13:2})));
  assert.equal(sft.parse(change(a,{50:0x02000000})).yChange,null);
  const tie=sft.parse(change(a,{52:x.shots[0].tick}));
  assert.equal(tie.delta[1],null);
  assert.equal(sft.compare(tie,y),null);
});

function imageBlob(data,slot,headerMinor=3) {
  // Test-only in-memory layout fixtures, never written to a card.
  const h=Buffer.alloc(64),core=slot===undefined;
  const base=core?0xe00000:0xe50000+slot*65536;
  const fields=[core?0x4b443153:0x4c503153,(headerMinor<<16)|2,base,base+1,data.length,16,sft.crc32(data)];
  fields.forEach((x,i)=>h.writeUInt32LE(x,4*i));
  sha(data).copy(h,32);
  return Buffer.concat([h,data]);
}
const dk=img("S1_DK.BIN",imageBlob(read("core/test.raw")));
const list=t=>img("S1_PLUG.LST",t);
const p=(name,n,minor=3)=>img(name,imageBlob(Buffer.alloc(16,0xfe),n,minor));
const lut=p("LUT.S1P",0);
const f=img("FLASH.S1P",flash);
test("Merge preserves comments, existing plugins and line endings",async()=>{
  for (const text of ["# hello\r\nLUT.S1P","lut.s1p\n","LUT.S1P   # comment\r\n","# 自定义\nLUT.S1P"]) {
    const result=await card.inspect([dk,list(text),lut]);
    assert.equal(result.images.length,1);
    assert.equal(Buffer.from(result.result).toString(),text+(text.endsWith("\n")?"":"\r\n")+"FLASH.S1P\r\n");
    const again=await card.inspect([dk,list(result.result),lut,f]);
    assert.equal(again.installed,true);
    assert.equal(again.result,null);
  }
});

test("Missing files, duplicates, wrong core, busy slots and overlong lists fail closed",async()=>{
  for (const set of [
    [list("")],[dk],[dk,list("LUT.S1P")],[dk,list("lut.s1p\nLUT.S1P"),lut],
    [dk,list("OTHER.S1P"),p("OTHER.S1P",5)],[dk,list("LUT.S1P\nx.s1p"),lut,p("x.s1p",0)],
    [dk,list("OTHER.S1P\nFLASH.S1P"),p("OTHER.S1P",5),f],
    [dk,list("NEXT.S1P"),p("NEXT.S1P",6,6)],
    [dk,list(""),p("FLASH.S1P",4)],[dk,list(""),f,f],
    [dk,list("#"+"x".repeat(503))],[dk,list("#"+"z".repeat(512))],
    [dk,list("\ufeffLUT.S1P"),lut],[dk,list("a/evil.s1p")],[dk,list("X.S1P\rb.s1p")],
    [dk,list("x\0")],[dk,list("FLASH.S1P"),img("FLASH.S1P",flash.subarray(0,-1))],
    [img("S1_DK.BIN",imageBlob(Buffer.from("LUTISTA_CORE_2_2"))),list("")],
    [dk,list("x.S1P"),img("x.s1p",Buffer.alloc(64))],
    [dk,list("x.S1P"),p("x.s1p",16)]
  ]) await assert.rejects(()=>card.inspect(set));
});

test("Core 2.5 keeps slot 5 for FLASH while upstream slots 3 and 4 stay occupied",async()=>{
  const core25=img("S1_DK.BIN",imageBlob(read("core/test.raw"),undefined,5));
  const names=["LUT.S1P","UNLOCK.S1P","TOOLS.S1P","REMOTE.S1P","BACKUP.S1P"];
  const existing=names.map((name,i)=>p(name,i));
  const result=await card.inspect([core25,list(names.join("\n")),...existing]);
  assert.equal(result.core.minor,5);
  assert.equal(result.core.runtime,5);
  assert.match(result.warning,/S1_BAK\.BIN/);
  assert.match(result.warning,/S1_WEB\.ELF/);
  assert.equal(result.installed,false);
  assert.deepEqual(result.images.map(x=>x.slot),[0,1,2,3,4]);
  assert.equal(Buffer.from(result.result).toString(),names.join("\n")+"\r\nFLASH.S1P\r\n");
  const six=await card.inspect([core25,list(result.result),...existing,f]);
  assert.equal(six.installed,true);
  assert.equal(six.result,null);
  assert.deepEqual(six.images.map(x=>x.slot),[0,1,2,3,4,5]);
  assert.equal(six.images[5].minor,3);
});

test("Card ABI gate limits installation to 2.5 and rejects unknown or inconsistent versions",async()=>{
  const core25=img("S1_DK.BIN",imageBlob(read("core/test.raw"),undefined,5));
  const next=p("NEXT.S1P",6,5);
  const ok=await card.inspect([core25,list("NEXT.S1P"),next]);
  assert.equal(ok.images[0].minor,5);
  const core24=img("S1_DK.BIN",imageBlob(Buffer.from("fixture_LUTISTA_CORE_2_4\0"),undefined,3));
  await assert.rejects(()=>card.inspect([core24,list("NEXT.S1P"),next]));
  const flashOn24=await card.inspect([core24,list(""),f]);
  assert.equal(flashOn24.core.runtime,4);
  assert.equal(flashOn24.installed,false);
  assert.equal(flashOn24.result,null);
  for (const marker of ["LUTISTA_CORE_2_3\0","LUTISTA_CORE_2_5\0LUTISTA_CORE_2_6\0",
                        "LUTISTA_CORE_2_4\0LUTISTA_CORE_2_5\0"]) {
    const bad=img("S1_DK.BIN",imageBlob(Buffer.from(marker)));
    await assert.rejects(()=>card.inspect([bad,list("")]));
  }
  for (const payload of [
    imageBlob(Buffer.from("fixture_LUTISTA_CORE_2_6\0"),undefined,5),
    imageBlob(Buffer.from("fixture_LUTISTA_CORE_2_5\0"),undefined,6),
    imageBlob(Buffer.from("fixture_LUTISTA_CORE_2_4\0"),undefined,5),
    imageBlob(Buffer.from("LUTISTA_CORE_2_5"),undefined,5),
    imageBlob(Buffer.from("nothing"),undefined,5)
  ]) await assert.rejects(()=>card.inspect([img("S1_DK.BIN",payload),list("")]));
  const wrongMajor=Buffer.from(imageBlob(Buffer.alloc(16),6,5));
  wrongMajor.writeUInt16LE(3,4);
  await assert.rejects(()=>card.inspect([core25,list("NEXT.S1P"),img("NEXT.S1P",wrongMajor)]));
});

test("Optional event sampling reports a bracket, no-change and mismatched settings",()=>{
  const [ok,miss,changed]=["edge","missed","af"].map(x=>sft.parse(read("probe-"+x+".SFT")));
  assert.deepEqual(ok.probe.range,[26,39]);
  assert.equal(ok.probe.max,13);
  assert.equal(ok.probe.reads,6);
  assert.equal(ok.probe.changes.length,2);
  assert.equal(miss.probe.range,null);
  assert.equal(miss.probe.changes.length,0);
  assert.equal(changed.flags,128);
  assert.equal(changed.probe.range,null);
  assert.deepEqual(changed.delta,[null,null,null]);
  assert.throws(()=>sft.parse(change(read("probe-edge.SFT"),{18:0})));
});

test("Release tail metadata agrees with on-camera review",()=>{
  const s=sft.parse(read("tail.SFT"));
  assert.equal(s.opts,8);
  assert.equal(s.halfGap,183);
  assert.equal(s.hold,485);
  assert.equal(s.shots.length,3);
  assert.deepEqual(s.delta,[147,233,1940]);
});
