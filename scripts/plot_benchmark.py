"""Plot measured team API results; refuse unfinished or failed runs."""
import argparse
from pathlib import Path

from scripts.benchmark_data import read_json, require


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--results",required=True)
    p.add_argument("--output",required=True,help="New directory for a shareable plot and summary")
    args=p.parse_args()
    source=Path(args.results)
    run=read_json(source/"run.json")
    require(run["status"]=="completed","Only a completed, valid run may produce the comparison report")
    rows=read_json(source/"summary.json")
    require(bool(rows) and all(r["successes"] and r["error_rate"]==0 for r in rows),"No valid summary")
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    output=Path(args.output)
    output.mkdir(parents=True,exist_ok=False)
    fig,axes=plt.subplots(1,3,figsize=(15,4.5))
    for engine,mode in sorted({(r["engine"],r["mode"]) for r in rows}):
        group=sorted([r for r in rows if (r["engine"],r["mode"])==(engine,mode)],key=lambda r:r["actual_selectivity"])
        for ax,key in zip(axes,["recall_at_10","client_p95_ms","search_p95_ms"]):
            ax.plot([r["actual_selectivity"]*100 for r in group],[r[key] for r in group],marker="o",label=f"{engine}/{mode}")
    for ax,title in zip(axes,["Recall@10","HTTP client p95 (ms)","API search p95 (ms)"]):
        ax.set_xscale("log")
        ax.set_xlabel("Actual eligible products (%)")
        ax.set_title(title)
        ax.grid(alpha=.2)
    axes[0].set_ylim(-.02,1.03)
    handles,labels=axes[0].get_legend_handles_labels()
    fig.legend(handles,labels,ncol=4,loc="lower center",bbox_to_anchor=(.5,-.08))
    fig.suptitle(run["scope"]+" | concurrency 1")
    fig.tight_layout()
    fig.savefig(output/"comparison.png",dpi=180,bbox_inches="tight")
    plt.close(fig)
    lines=["# 검색 벤치마크 실측 결과","",f"코드 revision: `{run['source_revision']}`", "",
           f"측정 범위: {run['scope']}. 요청 {run['requests']}회. warmup 제외.", "",
           "![실측 그래프](comparison.png)","",
           "| 선택도 | 엔진 | 모드 | Recall@10 | HTTP p50 ms | HTTP p95 ms | 검색 p95 ms |",
           "|---:|---|---|---:|---:|---:|---:|"]
    for r in rows:
        recall="N/A" if r["recall_at_10"] is None else f"{r['recall_at_10']:.4f}"
        lines.append(f"| {r['actual_selectivity']:.4%} | {r['engine']} | {r['mode']} | {recall} | {r['client_p50_ms']:.2f} | {r['client_p95_ms']:.2f} | {r['search_p95_ms']:.2f} |")
    lines += ["", "같은 임베딩의 정확 이웃 재현율이며 사람 기준의 적합도가 아니다. 반복 표본으로 독립 질의 수가 늘어나지는 않는다.",
              "HTTP 시간과 B의 직접 모듈 측정 시간을 합쳐 비교하지 않는다. exact 모드의 cutoff 동점은 ID Recall 차이를 만들 수 있다.",
              "이번 실행은 정적 검색 실험이며 동기화 지연과 Locust 동시 부하 결과는 포함하지 않는다."]
    (output/"summary.md").write_text("\n".join(lines)+"\n",encoding="utf-8")
    for name in ["run.json","summary.json","summary.csv"]:
        import shutil
        shutil.copyfile(source/name,output/name)
    print(output)


if __name__=="__main__":
    main()
