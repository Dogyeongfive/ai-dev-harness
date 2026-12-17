# 기존 Codex·Claude Code 채팅에서 사용하기

`ai-dev-harness`를 사용하려고 매 작업의 지시문을 채팅에 복사할 필요는 없습니다. 평소 쓰는 Codex 또는 Claude Code 채팅이 터미널 명령을 실행할 수 있다면, 작업 ID만 알려주고 `harness task context`를 읽게 하면 됩니다. 코드를 수정하는 동안에는 기존 앱의 편집·확인 기능을 그대로 사용합니다. `task review`는 별도의 새 공급자 호출로 검토하며, 수락은 사람이 결정합니다.

## 선택적 CLI 설치

이 저장소의 루트에서 **사용자가 원할 때** 다음을 실행할 수 있습니다.

```bash
uv tool install .
harness doctor
```

이 명령은 `harness` 실행 파일을 사용자 도구 디렉터리에 설치합니다. `harness`가 보이지 않으면 [uv 도구 설치 안내](https://docs.astral.sh/uv/guides/tools/)에 따라 `uv tool dir --bin`과 `PATH`를 확인하세요. 이 설치는 Codex나 Claude Code를 설치하거나 인증하지 않습니다. 설치하지 않고 사용하려면 이 저장소에서 `uv run harness`를 실행할 수 있습니다.

에이전트 채팅과 터미널이 **같은 상태 디렉터리**를 사용해야 합니다. `HARNESS_HOME`을 대상 Git 저장소 밖의 지속적인 비공개 디렉터리로 설정하거나, 모든 명령에 같은 `--home` 값을 전달하세요. 상태 디렉터리에는 작업 명세, 지시문, 검사 로그가 저장될 수 있습니다.

## 에이전트에게 줄 공통 지침 예시

아래 문장을 프로젝트의 `AGENTS.md` 또는 `CLAUDE.md`에 맞게 넣을 수 있습니다. 현재 CLI에 `project instructions` 명령은 없습니다.

```markdown
When the user gives a harness task ID, run `harness task context ID --role lead`
using the project's configured HARNESS_HOME. Read the task contract and follow
the repository instructions before editing. Stay within the requested scope.
After editing, run `harness task check ID` and inspect its output. Run
`harness task status ID` and report the changed files, check result, and any
remaining issue. Use `harness task review ID` when the user asks for an
independent review. Leave `harness task accept ID` to the human. Do not push,
deploy, or change credentials as part of this workflow.
```

여기서 `ID`는 실제 작업 ID로 바꿔 실행합니다. `HARNESS_HOME`을 설정하지 않았다면 지침의 명령마다 `harness --home <상태 디렉터리> ...`를 쓰도록 수정하세요. 에이전트가 CLI를 실행할 수 없는 채팅 환경에서는 터미널에서 `task context`를 출력해 붙여 넣는 방법을 사용합니다.

채팅에는 예를 들어 “작업 ID `abcdef123456`을 `harness`로 읽고 구현해 줘. 검사 결과와 변경 파일을 보여 줘. 수락은 하지 마.”라고 요청할 수 있습니다. `task run`은 에이전트를 추가로 자동 호출하는 별도 경로이므로, 채팅에서 이미 직접 수정하고 있는 작업에 자동 실행을 겹치지 않게 하세요.
