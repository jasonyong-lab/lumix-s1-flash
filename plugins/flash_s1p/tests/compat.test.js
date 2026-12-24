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
const flash=read("FLASH.S1P");
const sha=data=>createHash("sha256").update(data).digest();
const card=makeCardCheck(sft,sha(flash).toString("hex"));

test("Unchanged plugin passes both real Core markers, old logs lack physical edges",async()=>{
  for (const [minor,dir] of [[3,"core23"],[4,"core"]]) {
    const payload=read(dir+"/test.raw");
    const hdr=Buffer.alloc(64);
    const fields=[0x4b443153,0x00030002,0xe00000,0xe00001,payload.length,16,sft.crc32(payload)];
    fields.forEach((x,i)=>hdr.writeUInt32LE(x,4*i));
    sha(payload).copy(hdr,32);
    const report=await card.inspect([new File([hdr,payload],"S1_DK.BIN"),
      new File(["FLASH.S1P\n"],"S1_PLUG.LST"),new File([flash],"FLASH.S1P")]);
    assert.equal(report.core.runtime,minor);
    assert.equal(report.installed,true);
    const s=sft.parse(read("upgrade-2"+minor+".SFT"));
    assert.equal(s.abi,0x20000+minor);
    assert.deepEqual(s.delta,[minor===3?null:149,190,181]);
    assert.equal(s.presses.length,minor===3?0:1);
  }
});
