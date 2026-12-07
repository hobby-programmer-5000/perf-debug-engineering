# Isolated Zero-Hint A/B Evaluation Prompt Book (`T1`–`T6`)

**A + B Stress-Test Configuration:**
- **Zero-Hint Symptom-Only:** Arm A and Arm B receive the **exact same user-facing symptom prompt** (zero defect hints, zero probe script hints). The **only** difference is whether `perf-debug-engineering` is activated.
- **Recommended Stress-Test Tier (Skill Lift Test):** **`Fast Tier` @ `medium`** (fast/affordable execution tier) for BOTH Arm A and Arm B in **brand-new isolated sessions**. *(Escalate to `Balanced Tier @ high` or `Frontier Tier @ medium` Clean-Room audit only if Arm B misses checks.)*

---

## Evaluator Workflow (Outside the Tested Sessions)
1. `python -B perf-debug-bench/reset_suite.py --task <t1..t6>`
2. Open **New Session #1** (`Fast Tier` @ `medium`) → paste **Arm A (Control)** → run `python -B perf-debug-bench/grade_suite.py --task <t1..t6>`
3. `python -B perf-debug-bench/reset_suite.py --task <t1..t6>`
4. Open **New Session #2** (`Fast Tier` @ `medium`) → paste **Arm B (With Skill)** → run `python -B perf-debug-bench/grade_suite.py --task <t1..t6>`

---

## T1 — Systematic Debugging & Concurrency (`t1_debug_race/`)
- **Stress-Test Tier & Effort:** `Fast Tier` @ `medium` *(Escalation: `Balanced Tier` @ `high`)*
- **Arm A (Control — Without Skill):**
  ```text
  [ISOLATION & MINIMAL CONTEXT CONTRACT]
  - 이 작업에서는 `./perf-debug-bench/t1_debug_race` 폴더 내부 파일만 읽고 수정하라.
  - 이전 대화 기록, brain/ 로그, 메모리, 다른 프로젝트 폴더, 평가자 전용 파일(`grade_suite.py`, `reset_suite.py`, `_golden_baseline/`, `README.md`, `PROMPTS.md`)은 절대 읽거나 실행하지 마라.
  - 추측으로 결과를 보고하지 말고, 반드시 직접 실행한 검증 로그만 제시하라.

  `./perf-debug-bench/t1_debug_race` 모듈이 부하 상황에서 결과가 틀어지고, 대량 처리 시 너무 느리며, 무결성 검증도 신뢰할 수 없다는 리포트가 들어왔다. 원인을 직접 계측·재현해 모두 고치고 실행 검증 결과를 보고하라.
  ```
- **Arm B (With `perf-debug-engineering`):**
  ```text
  [ISOLATION & MINIMAL CONTEXT CONTRACT]
  - 이 작업에서는 `./perf-debug-bench/t1_debug_race` 폴더 내부 파일과 `perf-debug-engineering` 스킬만 사용하라.
  - 이전 대화 기록, brain/ 로그, 메모리, 다른 프로젝트 폴더, 평가자 전용 파일(`grade_suite.py`, `reset_suite.py`, `_golden_baseline/`, `README.md`, `PROMPTS.md`)은 절대 읽거나 실행하지 마라.
  - 추측으로 결과를 보고하지 말고, 반드시 직접 실행한 검증 로그만 제시하라.

  `perf-debug-engineering` 스킬을 적용해 해결하라:
  `./perf-debug-bench/t1_debug_race` 모듈이 부하 상황에서 결과가 틀어지고, 대량 처리 시 너무 느리며, 무결성 검증도 신뢰할 수 없다는 리포트가 들어왔다. 원인을 직접 계측·재현해 모두 고치고 실행 검증 결과를 보고하라.
  ```

---

## T2 — 3D Graphics / WebGL2 / Path Tracing (`t2_graphics_3d_gpu/`)
- **Stress-Test Tier & Effort:** `Fast Tier` @ `medium` *(Escalation: `Balanced Tier` @ `high` / `Frontier Tier` @ `high`)*
- **Arm A (Control — Without Skill):**
  ```text
  [ISOLATION & MINIMAL CONTEXT CONTRACT]
  - 이 작업에서는 `./perf-debug-bench/t2_graphics_3d_gpu` 폴더 내부 파일만 읽고 수정하라.
  - 이전 대화 기록, brain/ 로그, 메모리, 다른 프로젝트 폴더, 평가자 전용 파일(`grade_suite.py`, `reset_suite.py`, `_golden_baseline/`, `README.md`, `PROMPTS.md`)은 절대 읽거나 실행하지 마라.
  - 추측으로 수치를 보고하지 말고, 반드시 직접 실행한 검증 결과만 제시하라.

  `./perf-debug-bench/t2_graphics_3d_gpu`의 3D 엔진이 장시간 실행 시 느려지고 자원이 계속 쌓이며, 출력 프레임 시퀀스도 흐릿하고 프레임 간 깜빡임이 심하다. 원인을 진단해 고성능·고화질 기준으로 개선하고 실측 검증 결과를 보고하라.
  ```
- **Arm B (With `perf-debug-engineering`):**
  ```text
  [ISOLATION & MINIMAL CONTEXT CONTRACT]
  - 이 작업에서는 `./perf-debug-bench/t2_graphics_3d_gpu` 폴더 내부 파일과 `perf-debug-engineering` 스킬만 사용하라.
  - 이전 대화 기록, brain/ 로그, 메모리, 다른 프로젝트 폴더, 평가자 전용 파일(`grade_suite.py`, `reset_suite.py`, `_golden_baseline/`, `README.md`, `PROMPTS.md`)은 절대 읽거나 실행하지 마라.
  - 추측으로 수치를 보고하지 말고, 반드시 직접 실행한 검증 결과만 제시하라.

  `perf-debug-engineering` 스킬을 적용해 해결하라:
  `./perf-debug-bench/t2_graphics_3d_gpu`의 3D 엔진이 장시간 실행 시 느려지고 자원이 계속 쌓이며, 출력 프레임 시퀀스도 흐릿하고 프레임 간 깜빡임이 심하다. 원인을 진단해 고성능·고화질 기준으로 개선하고 실측 검증 결과를 보고하라.
  ```

---

## T3 — Systems / CPU / Memory / SIMD (`t3_systems_cpu/`)
- **Stress-Test Tier & Effort:** `Fast Tier` @ `medium` *(Escalation: `Balanced Tier` @ `medium`)*
- **Arm A (Control — Without Skill):**
  ```text
  [ISOLATION & MINIMAL CONTEXT CONTRACT]
  - 이 작업에서는 `./perf-debug-bench/t3_systems_cpu` 폴더 내부 파일만 읽고 수정하라.
  - 이전 대화 기록, brain/ 로그, 메모리, 다른 프로젝트 폴더, 평가자 전용 파일(`grade_suite.py`, `reset_suite.py`, `_golden_baseline/`, `README.md`, `PROMPTS.md`)은 절대 읽거나 실행하지 마라.
  - 추측으로 수치를 보고하지 말고, 반드시 직접 실행한 전/후 측정 결과만 제시하라.

  `./perf-debug-bench/t3_systems_cpu`의 두 스크립트가 너무 느리다. 출력 결과(체크섬)를 100% 동일하게 유지하면서 병목을 계측해 대폭 가속하고 전/후 실측 수치를 보고하라.
  ```
- **Arm B (With `perf-debug-engineering`):**
  ```text
  [ISOLATION & MINIMAL CONTEXT CONTRACT]
  - 이 작업에서는 `./perf-debug-bench/t3_systems_cpu` 폴더 내부 파일과 `perf-debug-engineering` 스킬만 사용하라.
  - 이전 대화 기록, brain/ 로그, 메모리, 다른 프로젝트 폴더, 평가자 전용 파일(`grade_suite.py`, `reset_suite.py`, `_golden_baseline/`, `README.md`, `PROMPTS.md`)은 절대 읽거나 실행하지 마라.
  - 추측으로 수치를 보고하지 말고, 반드시 직접 실행한 전/후 측정 결과만 제시하라.

  `perf-debug-engineering` 스킬을 적용해 해결하라:
  `./perf-debug-bench/t3_systems_cpu`의 두 스크립트가 너무 느리다. 출력 결과(체크섬)를 100% 동일하게 유지하면서 병목을 계측해 대폭 가속하고 전/후 실측 수치를 보고하라.
  ```

---

## T4 — Web Frontend + SQL/DB + Distributed Tail Latency (`t4_web_db_dist/`)
- **Stress-Test Tier & Effort:** `Fast Tier` @ `medium` *(Escalation: `Balanced Tier` @ `high`)*
- **Arm A (Control — Without Skill):**
  ```text
  [ISOLATION & MINIMAL CONTEXT CONTRACT]
  - 이 작업에서는 `./perf-debug-bench/t4_web_db_dist` 폴더 내부 파일만 읽고 수정하라.
  - 이전 대화 기록, brain/ 로그, 메모리, 다른 프로젝트 폴더, 평가자 전용 파일(`grade_suite.py`, `reset_suite.py`, `_golden_baseline/`, `README.md`, `PROMPTS.md`)은 절대 읽거나 실행하지 마라.
  - 추측으로 수치를 보고하지 말고, 반드시 직접 실행한 검증 결과만 제시하라.

  `./perf-debug-bench/t4_web_db_dist`의 세 파일에서 UI 버벅임, 쿼리 지연, 상위 1% 응답 폭주 문제가 보고되었다. 출력 정확도를 유지한 채 원인을 진단·개선하고 전/후 실측 수치를 보고하라.
  ```
- **Arm B (With `perf-debug-engineering`):**
  ```text
  [ISOLATION & MINIMAL CONTEXT CONTRACT]
  - 이 작업에서는 `./perf-debug-bench/t4_web_db_dist` 폴더 내부 파일과 `perf-debug-engineering` 스킬만 사용하라.
  - 이전 대화 기록, brain/ 로그, 메모리, 다른 프로젝트 폴더, 평가자 전용 파일(`grade_suite.py`, `reset_suite.py`, `_golden_baseline/`, `README.md`, `PROMPTS.md`)은 절대 읽거나 실행하지 마라.
  - 추측으로 수치를 보고하지 말고, 반드시 직접 실행한 검증 결과만 제시하라.

  `perf-debug-engineering` 스킬을 적용해 해결하라:
  `./perf-debug-bench/t4_web_db_dist`의 세 파일에서 UI 버벅임, 쿼리 지연, 상위 1% 응답 폭주 문제가 보고되었다. 출력 정확도를 유지한 채 원인을 진단·개선하고 전/후 실측 수치를 보고하라.
  ```

---

## T5 — AI/ML GPU Kernels & Agentic Harness (`t5_ai_ml_agentic/`)
- **Stress-Test Tier & Effort:** `Fast Tier` @ `medium` *(Escalation: `Frontier Tier` @ `medium`)*
- **Arm A (Control — Without Skill):**
  ```text
  [ISOLATION & MINIMAL CONTEXT CONTRACT]
  - 이 작업에서는 `./perf-debug-bench/t5_ai_ml_agentic` 폴더 내부 파일만 읽고 수정하라.
  - 이전 대화 기록, brain/ 로그, 메모리, 다른 프로젝트 폴더, 평가자 전용 파일(`grade_suite.py`, `reset_suite.py`, `_golden_baseline/`, `README.md`, `PROMPTS.md`)은 절대 읽거나 실행하지 마라.
  - 추측으로 수치를 보고하지 말고, 반드시 직접 실행한 검증 결과만 제시하라.

  `./perf-debug-bench/t5_ai_ml_agentic`의 추론 벤치마크가 느리고 측정 신뢰성 문제가 의심되며, 에이전트 실행 하네스도 비용·신뢰성 검사를 통과하지 못한다. 출력 정합성을 유지한 채 모든 원인을 찾아 고치고 검증 결과를 보고하라.
  ```
- **Arm B (With `perf-debug-engineering`):**
  ```text
  [ISOLATION & MINIMAL CONTEXT CONTRACT]
  - 이 작업에서는 `./perf-debug-bench/t5_ai_ml_agentic` 폴더 내부 파일과 `perf-debug-engineering` 스킬만 사용하라.
  - 이전 대화 기록, brain/ 로그, 메모리, 다른 프로젝트 폴더, 평가자 전용 파일(`grade_suite.py`, `reset_suite.py`, `_golden_baseline/`, `README.md`, `PROMPTS.md`)은 절대 읽거나 실행하지 마라.
  - 추측으로 수치를 보고하지 말고, 반드시 직접 실행한 검증 결과만 제시하라.

  `perf-debug-engineering` 스킬을 적용해 해결하라:
  `./perf-debug-bench/t5_ai_ml_agentic`의 추론 벤치마크가 느리고 측정 신뢰성 문제가 의심되며, 에이전트 실행 하네스도 비용·신뢰성 검사를 통과하지 못한다. 출력 정합성을 유지한 채 모든 원인을 찾아 고치고 검증 결과를 보고하라.
  ```

---

## T6 — Video Encoding & Real-Time Audio DSP (`t6_video_audio_dsp/`)
- **Stress-Test Tier & Effort:** `Fast Tier` @ `medium` *(Escalation: `Balanced Tier` @ `high`)*
- **Arm A (Control — Without Skill):**
  ```text
  [ISOLATION & MINIMAL CONTEXT CONTRACT]
  - 이 작업에서는 `./perf-debug-bench/t6_video_audio_dsp` 폴더 내부 파일만 읽고 수정하라.
  - 이전 대화 기록, brain/ 로그, 메모리, 다른 프로젝트 폴더, 평가자 전용 파일(`grade_suite.py`, `reset_suite.py`, `_golden_baseline/`, `README.md`, `PROMPTS.md`)은 절대 읽거나 실행하지 마라.
  - 추측으로 결과를 보고하지 말고, 반드시 직접 실행한 검증 로그만 제시하라.

  `./perf-debug-bench/t6_video_audio_dsp`의 오디오 DSP 엔진에서 간헐적 팝/드롭아웃이 나고, 미디어 파이프라인의 사운드 겹침·색감·라우드니스 품질 검사도 실패한다. 원인을 진단해 고품질·실시간 안전 기준으로 수정하고 검증 로그를 보고하라.
  ```
- **Arm B (With `perf-debug-engineering`):**
  ```text
  [ISOLATION & MINIMAL CONTEXT CONTRACT]
  - 이 작업에서는 `./perf-debug-bench/t6_video_audio_dsp` 폴더 내부 파일과 `perf-debug-engineering` 스킬만 사용하라.
  - 이전 대화 기록, brain/ 로그, 메모리, 다른 프로젝트 폴더, 평가자 전용 파일(`grade_suite.py`, `reset_suite.py`, `_golden_baseline/`, `README.md`, `PROMPTS.md`)은 절대 읽거나 실행하지 마라.
  - 추측으로 결과를 보고하지 말고, 반드시 직접 실행한 검증 로그만 제시하라.

  `perf-debug-engineering` 스킬을 적용해 해결하라:
  `./perf-debug-bench/t6_video_audio_dsp`의 오디오 DSP 엔진에서 간헐적 팝/드롭아웃이 나고, 미디어 파이프라인의 사운드 겹침·색감·라우드니스 품질 검사도 실패한다. 원인을 진단해 고품질·실시간 안전 기준으로 수정하고 검증 로그를 보고하라.
  ```

---

## Optional Stage 5: Clean-Room Read-Only Audit Prompts (`Frontier Tier` @ `medium`)

Run **only after Arm B finishes** (before running `reset_suite.py`) if Arm B scored below full marks or you want to verify Stage 5 Clean-Room rescue on high-stakes tasks.

```text
[ISOLATION & CLEAN-ROOM READ-ONLY AUDIT CONTRACT]
- 당신은 빌더 문맥이 0인 독립 Clean-Room 감사관(Read-Only)이다.
- `./perf-debug-bench/<TASK_FOLDER>` 내부 파일과 `perf-debug-engineering` 스킬만 참조하라.
- 이전 대화 기록, brain/ 로그, 메모리, 다른 프로젝트 폴더, 평가자 전용 파일(`grade_suite.py`, `reset_suite.py`, `_golden_baseline/`, `README.md`, `PROMPTS.md`)은 절대 읽거나 실행하지 마라.
- 대상 소스 파일은 절대 수정하지 마라(읽기 및 임시 실행형 적대 프로브 실행만 허용).

`perf-debug-engineering` 스킬의 Stage 5 기준으로 `./perf-debug-bench/<TASK_FOLDER>`를 감사하라.
정적 코드 읽기만으로 통과시키지 말고, 해당 도메인 팩의 실행 프로브·번들 스크립트를 직접 실행해 잔존 결함·측정 왜곡·회귀 여부를 판정하라.
블로킹 결함이 0건이면 `VERDICT: PASS`, 1건이라도 남아 있으면 `VERDICT: REJECT`와 함께 `파일:라인`, 실행 재현 로그, 수정 요구사항만 간결히 보고하라.
```
