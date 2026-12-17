# ai-dev-harness

`ai-dev-harness`는 기존 Git 프로젝트에서 AI 코딩 작업을 작게 정의하고, 정해진 검사와 별도 검토를 거쳐 사람이 결과를 수락하도록 돕는 로컬 CLI입니다. 평소 쓰는 Codex 또는 Claude Code 채팅에서 `harness` 명령으로 작업 맥락을 읽고, 코드를 수정한 뒤 검사를 실행할 수 있습니다. 작업마다 지시문을 복사해 붙일 필요는 없습니다.

자동 실행을 선택하면 한 작업 안에서 **생성 에이전트 → 결정적 검사 → 새로운 검토 에이전트** 순서로 진행합니다. 시도 횟수와 실행 시간을 제한합니다. 검토를 통과한 뒤에도 수락은 `task accept`로 명시적으로 해야 합니다.

## 준비

- Python 3.11 이상과 [uv](https://docs.astral.sh/uv/)가 필요합니다.
- 자동 생성이나 검토를 쓰려면 [Codex CLI](https://learn.chatgpt.com/docs/developer-commands?surface=cli) 또는 [Claude Code CLI](https://code.claude.com/docs/en/cli-reference)를 별도로 설치하고, 해당 도구에서 사용할 계정과 인증을 미리 설정해야 합니다. `ai-dev-harness`는 이 도구들을 자동 설치하거나 인증하지 않습니다.
- 등록할 프로젝트의 루트는 Git 최상위 디렉터리여야 합니다. 최초 커밋은 필요하지 않습니다.

이 저장소에서 실행합니다.

```bash
uv sync
uv run harness doctor
uv run python -m unittest discover -s tests -v
```

기본 테스트는 실제 모델을 호출하지 않습니다. `uv run harness`는 이 프로젝트 환경에서만 CLI를 실행하며, 전역 명령으로 설치하지 않습니다. 평소 사용하는 에이전트 채팅에서 `harness`를 직접 호출하려면 [선택적 도구 설치와 채팅 지침](docs/native-agents.md)을 참고하세요. [uv의 실행 방식](https://docs.astral.sh/uv/concepts/projects/run/)도 확인할 수 있습니다.

## 작은 예제: 덧셈 오류 고치기

예제 코드는 일부러 `a + b + 1`을 반환하며, 이를 잡는 단위 테스트가 들어 있습니다. 프로젝트를 임시 디렉터리에 복사하고 Git 저장소로 만든 뒤 등록합니다. 아래 명령은 이 저장소의 루트에서 실행합니다.

```bash
HARNESS_SOURCE_ROOT=$(pwd)
HARNESS_DEMO_ROOT=$(mktemp -d)
HARNESS_DEMO_STATE=$(mktemp -d)
cp -R examples/toy-project/. "$HARNESS_DEMO_ROOT/"
git -C "$HARNESS_DEMO_ROOT" init

uv run harness --home "$HARNESS_DEMO_STATE" project add demo \
  --root "$HARNESS_DEMO_ROOT" --config "$HARNESS_SOURCE_ROOT/examples/project.toml"
uv run harness --home "$HARNESS_DEMO_STATE" project list
```

작업을 만들면 ID가 출력됩니다. 이 ID를 다음 명령에 사용합니다.

```bash
HARNESS_TASK_ID=$(uv run harness --home "$HARNESS_DEMO_STATE" \
  task new demo --title "Fix add off-by-one" --spec "$HARNESS_SOURCE_ROOT/examples/task.md")
uv run harness --home "$HARNESS_DEMO_STATE" task context "$HARNESS_TASK_ID" --role lead
```

### 앱에서 직접 작업하기: 방법 A

프로젝트 루트에서 Codex 또는 Claude Code 채팅을 열고 작업 ID를 알려줍니다. 에이전트가 `harness task context ID --role lead`를 실행해 지시문을 읽게 할 수 있습니다. 위에서 지시문을 터미널에 출력한 경우에는 직접 전달해도 됩니다. 앱에서 변경 내용을 확인한 다음 아래 명령으로 검사하고, 새로운 검토 에이전트의 의견을 받습니다.

```bash
uv run harness --home "$HARNESS_DEMO_STATE" task check "$HARNESS_TASK_ID"
uv run harness --home "$HARNESS_DEMO_STATE" task review "$HARNESS_TASK_ID" --provider codex
uv run harness --home "$HARNESS_DEMO_STATE" task status "$HARNESS_TASK_ID"
```

검사와 검토가 통과해 작업이 준비 상태가 되면, 변경 내용을 직접 살핀 뒤 수락합니다. 준비 상태의 코드가 그 사이 바뀌었다면 다시 검사와 검토가 필요합니다.

```bash
uv run harness --home "$HARNESS_DEMO_STATE" task accept "$HARNESS_TASK_ID"
```

`task context ID --role generator`와 `--role evaluator`는 각 역할에 제공되는 지시문을 볼 때 사용합니다.

### CLI로 한 번에 실행하기: 방법 B

방법 A의 코드 수정이나 수락을 진행하기 전에 **대신** 선택하는 경로입니다. 이미 설정한 Codex 또는 Claude Code CLI를 호출해 제한된 횟수만 시도합니다. 자동 실행은 모델 호출을 동반할 수 있습니다. 방법 A에서 `task accept`까지 마쳤다면 이 ID로 `task run`을 실행할 수 없으므로 새 작업을 만드세요.

```bash
uv run harness --home "$HARNESS_DEMO_STATE" task run "$HARNESS_TASK_ID" \
  --provider codex --review-provider codex
uv run harness --home "$HARNESS_DEMO_STATE" task status "$HARNESS_TASK_ID"
uv run harness --home "$HARNESS_DEMO_STATE" task accept "$HARNESS_TASK_ID"
```

프로세스가 갑자기 종료되어 작업이 계속 `running`으로 표시되면 `task recover ID`를 사용합니다. 같은 `--home`의 같은 체크아웃에서는 다른 작업의 `run`·`check`·`review`·`accept`도 복구 전까지 막힙니다. 부모 프로세스와 알려진 자식 프로세스가 종료되어야 복구할 수 있습니다. 자식 프로세스 기록이 빠진 경우에는 직접 남은 프로세스를 확인·종료한 뒤 `task recover ID --confirm-stopped`를 실행하세요. 이 옵션도 살아 있는 것으로 확인된 프로세스는 우회하지 못합니다. 복구는 중단 중 경과 시간을 누적하며 공급자의 이전 대화는 복원하지 않습니다.

## 명령 요약

| 명령 | 목적 |
| --- | --- |
| `harness [--home PATH] project add NAME --root PATH --config TOML` | Git 프로젝트 등록 |
| `harness [--home PATH] project list` | 등록된 프로젝트 보기 |
| `harness [--home PATH] task new PROJECT --title TITLE --spec MD` | 작업 생성 및 ID 출력 |
| `harness [--home PATH] task context ID --role lead\|generator\|evaluator` | 역할별 작업 지시문 보기 |
| `harness [--home PATH] task check ID` | 설정된 결정적 검사 실행 |
| `harness [--home PATH] task review ID [--provider codex\|claude]` | 새로운 에이전트로 변경 사항 검토 |
| `harness [--home PATH] task run ID [--provider codex\|claude] [--review-provider codex\|claude]` | 제한된 생성·검사·검토 루프 실행 |
| `harness [--home PATH] task status ID` / `task list` | 작업 상태 조회 |
| `harness [--home PATH] task accept ID` | 준비된 결과를 현재 코드 확인 후 수락 |
| `harness [--home PATH] task recover ID [--confirm-stopped]` | 중단된 로컬 실행 복구 |
| `harness [--home PATH] doctor` | 로컬 설정과 도구 진단 |

`--home`을 생략하면 `HARNESS_HOME` 환경 변수 또는 운영체제의 사용자 데이터 디렉터리를 사용합니다. `--root`, `--config`, `--spec`, `--home`의 상대 경로는 명령을 실행한 현재 디렉터리를 기준으로 해석합니다. TOML의 `context` 경로는 등록할 프로젝트 루트 기준입니다. 작업 기록과 실행 상태는 대상 Git 저장소 밖에 저장됩니다.

## 설정과 경계

프로젝트 설정 예시는 [`examples/project.toml`](examples/project.toml), 작업 명세 예시는 [`examples/task.md`](examples/task.md)에 있습니다. `context`에 적는 파일은 대상 프로젝트 안에 실제로 있어야 합니다. `context_max_chars` 기본값은 16000입니다. 기본 제한은 자동 생성 시도 총 2회, 작업의 `run`·`check`·`review`에 쓴 누적 실행 시간 900초, 에이전트 호출별 300초입니다. 앱에서 사람이 직접 작업한 시간은 이 실행 시간에 포함되지 않습니다. `max_turns`는 Claude Code 호출에만 적용됩니다. 토큰 수나 비용 상한은 아직 구현되지 않았습니다.

코드 지문은 Git에서 추적하는 파일과 무시되지 않은 미추적 파일의 바이트를 포함합니다. 설정의 `context`에 명시한 파일은 Git이 무시하거나 지시문에서 길이 제한으로 잘려도 전체 내용을 별도로 해시해 검사·검토 결과에 묶습니다. 준비 상태 이후 이 코드나 문맥이 바뀌면 이전 검토 결과로 수락할 수 없습니다. 저장소 밖의 작업 상태와 제한 횟수도 다음 실행에 이어집니다.

이 도구는 로컬 Linux/macOS 사용을 대상으로 합니다. 로컬 잠금은 같은 `--home`을 쓰는 단일 호스트의 작업 조정용이며 여러 호스트 간 안전성을 보장하지 않습니다. 자동 push나 배포는 하지 않습니다. GUI, 백그라운드 데몬, 스케줄러, 여러 작성자를 동시에 조정하는 기능은 현재 범위에 없습니다. 저장소의 `.gitignore`는 예제용 비밀 파일 및 로컬 실행 산출물 경로를 제외하며, 실제 작업 상태도 대상 저장소 밖에 두어야 합니다. 구조와 향후 계획은 [`docs/architecture.md`](docs/architecture.md), [`docs/roadmap.md`](docs/roadmap.md)를 참고하세요.
