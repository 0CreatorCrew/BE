"""CAPA 그래프 조립.

```
START ─Send×안→ write_one → finish → END        (쓸 안이 없으면 START → finish)
```
`write_one`은 안 하나의 서브그래프(`write.py`)를 돌린다.
`build_capa_graph(model_factory)`로 만들어 테스트에서 가짜 모델을 넣을 수 있다.
checkpointer는 붙이지 않는다 (한 번에 끝까지 도는 실행, AGENTS.md).
"""

from langgraph.graph import END, START, StateGraph

from app.agents.capa import nodes
from app.agents.capa.state import CapaState
from app.agents.capa.write import ModelFactory, build_write_graph
from app.core.llm import get_model


def build_capa_graph(model_factory: ModelFactory = get_model):
    write_graph = build_write_graph(model_factory)

    builder = StateGraph(CapaState)
    builder.add_node("write_one", nodes.make_write_one(write_graph))
    builder.add_node("finish", nodes.finish)
    builder.add_conditional_edges(START, nodes.fan_out, ["write_one", "finish"])
    builder.add_edge("write_one", "finish")
    builder.add_edge("finish", END)
    return builder.compile(name="capa")


capa_graph = build_capa_graph()
