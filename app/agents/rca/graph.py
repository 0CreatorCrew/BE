"""RCA 그래프 조립.

```
START → gather → hypothesize ─Send×가설→ five_why → relate → consolidate → prioritize → draft → END
```
`build_rca_graph(model_factory)`로 만들어 테스트에서 가짜 모델을 넣을 수 있다.
checkpointer는 붙이지 않는다 (한 번에 끝까지 도는 실행, AGENTS.md).
"""

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from app.agents.rca import nodes
from app.agents.rca.five_why import ModelFactory, build_five_why_graph
from app.agents.rca.state import CONTEXT_KEY, RcaState
from app.core.llm import get_model


def _fan_out(state: RcaState, config: RunnableConfig) -> list[Send]:
    return [
        Send(
            "five_why",
            {
                CONTEXT_KEY: state[CONTEXT_KEY],
                "screening": state["screening"],
                "hypothesis": h,
            },
        )
        for h in state["hypotheses"]
    ]


def build_rca_graph(model_factory: ModelFactory = get_model):
    five_why_graph = build_five_why_graph(model_factory)

    builder = StateGraph(RcaState)
    builder.add_node("gather", nodes.gather)
    builder.add_node("hypothesize", nodes.make_hypothesize(model_factory))
    builder.add_node("five_why", nodes.make_five_why(model_factory, five_why_graph))
    builder.add_node("relate", nodes.relate)
    builder.add_node("consolidate", nodes.make_consolidate(model_factory))
    builder.add_node("prioritize", nodes.make_prioritize(model_factory))
    builder.add_node("draft", nodes.make_draft(model_factory))

    builder.add_edge(START, "gather")
    builder.add_edge("gather", "hypothesize")
    builder.add_conditional_edges("hypothesize", _fan_out, ["five_why"])
    builder.add_edge("five_why", "relate")
    builder.add_edge("relate", "consolidate")
    builder.add_edge("consolidate", "prioritize")
    builder.add_edge("prioritize", "draft")
    builder.add_edge("draft", END)
    return builder.compile(name="rca")


rca_graph = build_rca_graph()
