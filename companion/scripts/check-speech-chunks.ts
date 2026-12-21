// 実行: node --experimental-strip-types scripts/check-speech-chunks.ts（Node 22.6 以上）
import assert from "node:assert/strict";
import { splitSpeechChunks } from "../src/speechChunks.ts";

assert.deepEqual(splitSpeechChunks(""), []);
assert.deepEqual(splitSpeechChunks("了解。"), ["了解。"]);

const long =
  "今日の東京は晴れです。気温は朝が十二度、昼には十八度まで上がる見込みです、風は弱く、夜は少し冷えます。傘は要りません！明日は曇りでしょう？";
const chunks = splitSpeechChunks(long);
assert.equal(chunks.join(""), long, "文字を落とさない");
assert.ok(chunks[0].length <= 12 + 12, "先頭は短い");
for (let i = 1; i < chunks.length; i++) {
  const single = !/[。！？、]./.test(chunks[i]); // 1 文だけの塊は伸ばせないので除く
  assert.ok(single || chunks[i].length <= Math.max(12, chunks[i - 1].length * 1.2), `chunk ${i} が長すぎる`);
}
assert.ok(chunks.length >= 3);

// Markdown は分割前に外れる
assert.deepEqual(splitSpeechChunks("**重要**です。"), ["重要です。"]);
assert.deepEqual(splitSpeechChunks("[りんご、みかん](http://x.invalid/a)です。"), ["りんご、みかんです。"]);
assert.deepEqual(splitSpeechChunks("```\n```"), []);
// 改行で切れ、空の塊は出ない
assert.deepEqual(splitSpeechChunks("あ\n\nい"), ["あい"]);
console.log("speechChunks ok", chunks);
