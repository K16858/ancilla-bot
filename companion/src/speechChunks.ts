// 返答を読み上げ用の塊に分ける。次の塊の合成が前の塊の再生中に終わるよう、先頭は短く、以降は前の 1.2 倍までにする。

/** 返答待ちの間に流す相づち。Core 起動時の事前合成（ancilla_bot/api/tts_client.py の FILLER_PHRASES）と同じ文字列にすること。 */
export const FILLER_PHRASES = ["えっと", "ちょっと待ってね", "調べるね"] as const;

const FIRST_MAX = 12;
const GROWTH = 1.2;

/** 読み上げで邪魔な Markdown（リンク・コードフェンス・太字記号）を外す。分割位置がずれないよう分割の前に行う。 */
function plain(text: string): string {
  return text
    .replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/```[^\n]*\n?/g, "")
    .replace(/(\*\*|__|~~|`)/g, "");
}

export function splitSpeechChunks(reply: string): string[] {
  const segments = plain(reply).match(/[^。！？、\n]*[。！？、]+|[^。！？、\n]+/g) ?? [];
  const chunks: string[] = [];
  let cur = "";
  for (const seg of segments.map((s) => s.trim()).filter(Boolean)) {
    const limit = chunks.length === 0 ? FIRST_MAX : Math.max(FIRST_MAX, chunks[chunks.length - 1].length * GROWTH);
    if (cur && cur.length + seg.length > limit) {
      chunks.push(cur);
      cur = seg;
    } else {
      cur += seg;
    }
  }
  if (cur) chunks.push(cur);
  return chunks;
}
