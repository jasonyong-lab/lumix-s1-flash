// SPDX-License-Identifier: GPL-2.0-only
// Only accept verified SFT bytes over stdin. Do not load code or paths from archives.
"use strict";
const fs = require("node:fs");
const path = require("node:path");
const {createHash} = require("node:crypto");
const {createInterface} = require("node:readline");
const adjacent = path.join(__dirname, "sft.js");
const sft = require(fs.existsSync(adjacent) ? adjacent : "../plugins/flash_s1p/viewer/sft.js");
const reader = createInterface({input:process.stdin, crlfDelay:Infinity});
let synthetic = false, total = 0, invalid = 0, flagged = 0;
const pair = new Map();
reader.on("line", line => {
  const rec = JSON.parse(line);
  if (rec.format === "s1-flash-export-v1") {
    synthetic = rec.synthetic;
    console.log(JSON.stringify({format:"s1-flash-analysis-v1", synthetic,
      units:"RTOS ticks", delta_order:["full_press_to_jpeg1","jpeg1_to_jpeg2","jpeg2_to_jpeg3"],
      note:"JPEG callback times only. Not measured exposure or flash timing."}));
    return;
  }
  const raw = Buffer.from(rec.data, "base64");
  if (createHash("sha256").update(raw).digest("hex") !== rec.id) throw Error("receipt mismatch");
  total++;
  try {
    const v = sft.parse(raw);
    if (v.warnings.length) flagged++;
    if (synthetic && (v.tag===1 || v.tag===2)) pair.set(v.tag,v);
    console.log(JSON.stringify({id:rec.id, synthetic, valid:true, seen_count:rec.seen_count,
      session:v.session, tag:v.tag, label:sft.tags[v.tag], abi:v.abi, build:v.build,
      rows:v.count, flags:v.flags, dropped:v.dropped, warnings:v.warnings, full_presses:v.presses.length,
      jpeg_candidates:v.shots.length, delta_ticks:v.delta, mean_luma:v.sample, luma_delta:v.yChange}));
  } catch (e) {
    invalid++;
    console.log(JSON.stringify({id:rec.id, synthetic, valid:false, error:e.message}));
  }
});
reader.on("close", () => {
  const summary = {total, invalid, flagged, synthetic};
  if (synthetic && total===2 && pair.size===2) {
    summary.simulated_b_minus_a_ticks = sft.compare(pair.get(1),pair.get(2));
  }
  console.log(JSON.stringify(summary));
  if (invalid) process.exitCode=2;
});
