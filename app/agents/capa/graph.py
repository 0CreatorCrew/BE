"""CAPA 흐름 그래프. 안 하나(원인 × 조치 유형) = thread 하나.

```
START → write(초안) → review ─승인→ write(평가 계획) → review ─승인→ execute ⟨조치 대기⟩
          ↑   │          └─반려(사유)→ write (같은 단계)        │ CAPA 보고서 승인 + 조치 완료
          │   └─실패→ hold ⟨재시도 대기⟩ ─재시도─┐               ▼
          └──────────────────────────────────────┘   write(유효성 평가) → review ─승인→ END
```
- `write`: 안 하나를 쓰는 서브그래프(`write.py`: research ⇄ tools → write → check).
  유효성 평가는 조치 후 배치 비교·판정(`evaluation.assess`, 결정적)을 LLM이 설명한다.
- `review`·`hold`·`execute`: 사람(또는 확정)을 기다린다. 서비스가 `Command(resume=ReviewAnswer)`로
  이어 간다.
- 흐름이 멈춘 곳·버전·승인된 내용은 checkpointer(thread)에 남는다. 서비스는 멈춘 곳
  (`FlowPause`)을 검토 이력(`capa_action_revision`)에 기록한다.

`build_capa_graph(model_factory)`로 만들어 테스트에서 가짜 모델을 넣을 수 있다.
checkpointer는 lifespan이 붙인다 (`Agent(memory=True)`).
"""

from langgraph.graph import END, START, StateGraph

from app.agents.capa import nodes
from app.agents.capa.state import CapaFlowState
from app.agents.capa.write import build_write_graph
from app.agents.model_routing import ModelFactory
from app.core.llm import get_model


def build_capa_graph(model_factory: ModelFactory = get_model):
    builder = StateGraph(CapaFlowState)
    builder.add_node("write", nodes.make_write(build_write_graph(model_factory)))
    builder.add_node("review", nodes.review)
    builder.add_node("hold", nodes.hold)
    builder.add_node("execute", nodes.execute)
    builder.add_edge(START, "write")
    builder.add_conditional_edges("write", nodes.after_write, ["review", "hold"])
    builder.add_conditional_edges("review", nodes.after_review, ["write", "execute", END])
    builder.add_edge("hold", "write")
    builder.add_edge("execute", "write")
    return builder.compile(name="capa")


capa_graph = build_capa_graph()
