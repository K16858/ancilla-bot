---
name: homeassistant
description: Home Assistant のスマートホーム機器の状態を調べ、操作する手順。照明・エアコン・センサー・ドアなど家の機器についての依頼で使う。
requires:
  capabilities:
    - ha_states
    - ha_call_service
---

機器は Home Assistant 経由で扱う。操作の前に必ず状態を調べる。

- **調べる (`ha_states`)**: まず `domain` で絞る（`light` / `switch` / `climate` / `sensor` / `binary_sensor` など）。全件は多いので避ける。`friendly_name` で利用者の言う機器を探し、候補が複数あれば利用者に確認する。1つに決まったら `entity_id` を指定して現在の状態を見る。
- **操作する (`ha_call_service`)**: `domain` / `service` / `entity_id` を指定する（例: `light` `turn_on`、明るさは `data` に `{"brightness_pct": 50}`）。実機を動かすので、承認モードに従って承認を求められる。承認待ちのときは何をするかを一言で伝える。entity_id を推測で組み立てない。
- 操作のあとは、返ってきた `changed` の状態を見て、実際に変わったかを答える。変わっていなければ、そう伝える。
- 鍵・ガレージ・暖房など安全に関わる機器は、依頼が明確なときだけ操作する。

## 状態の変化でルーチンを動かす

ドアやモーションセンサーの変化を引き金にできる。設定の `HA_EVENT_ENTITIES` にその機器（例 `binary_sensor.front_door`、`binary_sensor.*_door`）を入れておく（初めて設定したときは再起動が要る）。そのうえで、イベントのルーチンを作る。イベントは `homeassistant.state_changed`、`match` に entity_id（例 `binary_sensor.front_door`）を入れると、その機器だけで動く。イベントの payload に `from` / `to` が入る（例: `off` から `on` で開いた）。ルーチンでの操作にも承認の方針が適用される。
