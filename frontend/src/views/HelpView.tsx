/**
 * HelpView.tsx —— 主界面只给入口，不把整本说明书重新塞回工作区。
 *
 * 这里保留首次使用真正需要的最短路径；按钮明细、参数含义、故障排查和
 * 能力边界统一维护在 `docs/使用手册.md`，避免界面文案与说明书各写一套。
 */
import { useState } from "react";
import { CollapsibleSection } from "../components/CollapsibleSection";
import { Tag } from "../components/Badge";
import { Button } from "../components/Button";
import { commands, useStore } from "../data/store";
import { finishCommand, recordCommandStart } from "../data/logs";
import { requestStepNavigation } from "../shell/step_navigation";
import { useTranslation, type TranslationKey } from "./i18n";

const QUICK_STEPS = ["帮助.快速.一", "帮助.快速.二", "帮助.快速.三", "帮助.快速.四"] as const satisfies readonly TranslationKey[];
const viewportActions = ["帮助.三维.旋转", "帮助.三维.平移", "帮助.三维.缩放", "帮助.三维.适配"] as const satisfies readonly TranslationKey[];
const warningItem = ["帮助.注意.暂停", "帮助.注意.模拟", "帮助.注意.急停"] as const satisfies readonly TranslationKey[];

export function HelpView() {
  const t = useTranslation();
  const project = useStore((s) => s.project.data);
  const simulation = useStore((s) => s.simulation.data);
  const connection = useStore((s) => s.connection);
  const [busy, setBusy] = useState("");
  const [note, setNote] = useState("");
  const hasController = Boolean(project?.active_controller);
  const canSend = connection === "connected";

  const openExample = async () => {
    setBusy("example");
    try {
      const startedAt = recordCommandStart();
      const receipt = await commands.loadExperiment("ur5e_pd_tracking");
      const result = finishCommand("command.experiment", receipt, startedAt, { module: "帮助" });
      setNote(result.passed ? t("帮助.示例已加载") : (result.description || t("日志.无说明")));
      if (receipt.passed) requestStepNavigation("验证");
    } finally {
      setBusy("");
    }
  };

  const runOrPause = async () => {
    const action = simulation?.state === "running" ? "pause" : "run";
    setBusy("simulation");
    try {
      const startedAt = recordCommandStart();
      const receipt = await commands.controlSimulation(action);
      const result = finishCommand("command.simulation", receipt, startedAt, { module: "帮助" });
      setNote(result.passed ? "" : (result.description || t("日志.无说明")));
    } finally {
      setBusy("");
    }
  };

  const resetSimulation = async () => {
    setBusy("simulation");
    try {
      const startedAt = recordCommandStart();
      const receipt = await commands.controlSimulation("reset");
      const result = finishCommand("command.simulation", receipt, startedAt, { module: "帮助" });
      setNote(result.passed ? "" : (result.description || t("日志.无说明")));
    } finally {
      setBusy("");
    }
  };

  return (
    <div className="space-y-2">
      <CollapsibleSection title={t("帮助.快速标题")} badge={<Tag>{t("帮助.新手")}</Tag>}>
        <ol className="list-decimal space-y-1 pl-5">
          {QUICK_STEPS.map((key) => <li key={key}>{t(key)}</li>)}
        </ol>
        <div className="mt-2 flex flex-wrap items-center gap-1.5">
          <Button variant="primary" size="small" disabled={busy !== "" || !canSend}
                  onPress={() => void openExample()}>
            {busy === "example" ? "…" : t("帮助.打开示例")}
          </Button>
          <Button variant="secondary" size="small" onPress={() => requestStepNavigation("定义")}>
            {t("帮助.去定义")}
          </Button>
          <Button variant="ghost" size="small" onPress={() => requestStepNavigation("验证")}>
            {t("帮助.去验证")}
          </Button>
          <Button variant="ghost" size="small" onPress={() => requestStepNavigation("监控")}>
            {t("帮助.去监控")}
          </Button>
        </div>
        <div className="mt-2 rounded border px-2 py-1.5 text-[0.85em]"
             style={{ borderColor: "var(--border)", background: "var(--bg-frame)" }}>
          <div>{hasController
            ? t("帮助.下一步.已启用", { controller: project?.active_controller ?? "" })
            : t("帮助.下一步.未启用")}</div>
          <div className="mt-1 flex flex-wrap items-center gap-1.5">
            {hasController ? (
              <Button size="small" variant="primary" disabled={busy !== "" || !canSend}
                      onPress={() => void runOrPause()}>
                {simulation?.state === "running" ? t("仿真控制.暂停") : t("帮助.运行当前仿真")}
              </Button>
            ) : (
              <Button size="small" variant="primary" onPress={() => requestStepNavigation("定义")}>
                {t("帮助.去算法库")}
              </Button>
            )}
            <Button size="small" variant="secondary"
                    disabled={busy !== "" || !canSend}
                    onPress={() => void resetSimulation()}>
              {t("仿真控制.复位")}
            </Button>
          </div>
        </div>
        {note ? <p className="mt-1 text-[0.85em] text-dim" role="status">{note}</p> : null}
      </CollapsibleSection>

      <CollapsibleSection title={t("帮助.三维标题")} defaultOpen={false}>
        <ul className="space-y-1">
          {viewportActions.map((key) => <li key={key}>{t(key)}</li>)}
        </ul>
      </CollapsibleSection>

      <CollapsibleSection title={t("帮助.说明书标题")}>
        <p>{t("帮助.说明书说明")}</p>
        <div className="panel mt-2 break-all px-2 py-1.5 monospace">docs/使用手册.md</div>
        <p className="mt-2 text-[0.85em] text-dim">{t("帮助.悬浮提示")}</p>
      </CollapsibleSection>

      <CollapsibleSection title={t("帮助.注意标题")} defaultOpen={false}>
        <ul className="space-y-1" style={{ color: "var(--warn)" }}>
          {warningItem.map((key) => <li key={key}>{t(key)}</li>)}
        </ul>
      </CollapsibleSection>
    </div>
  );
}
