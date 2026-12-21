// 実行: node --experimental-strip-types scripts/check-job-report.ts（Node 22.6 以上）
import assert from "node:assert/strict";
import { classifyNotification, jobReportSpeech } from "../src/notifications.ts";
import type { NotificationItem } from "../src/types.ts";

const n = (o: Partial<NotificationItem>): NotificationItem => ({
  id: 1, created_at: "", source: "job", category: "task", level: "info", title: "明日の天気", message: "完了", detail: null, ...o,
});

assert.equal(jobReportSpeech(n({ message: "晴れです。" })), "頼まれた仕事が終わりました。明日の天気。晴れです。");
const long = jobReportSpeech(n({ message: "## 結果\n- **晴れ**のち曇りで、気温は十八度です。傘は要りません。" }));
assert.equal(long, "頼まれた仕事が終わりました。明日の天気。結果 晴れのち曇りで、気温は十八度です。。詳しくは画面で見てね");
assert.ok(!/[*#]/.test(long));
assert.ok(jobReportSpeech(n({ message: "あ".repeat(200) })).endsWith("詳しくは画面で見てね"));
assert.equal(jobReportSpeech(n({ level: "warning" })), "頼まれた仕事ができませんでした。明日の天気。");
assert.equal(jobReportSpeech(n({ level: "notice", title: null })), "頼まれた仕事で、確認したいことがあります。");

assert.equal(classifyNotification(n({}), false), "interrupt");
assert.equal(classifyNotification(n({}), true), "badge_only");
assert.equal(classifyNotification(n({ source: "", category: "task" }), false), "interrupt");
assert.equal(classifyNotification(n({ source: "x", category: "digest" }), false), "toast");
console.log("job report ok");
