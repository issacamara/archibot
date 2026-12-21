import "./styles.css";
import { Shell } from "./layout/Shell";
import { itemOf, runIdOf, type Path } from "./layout/router";
import { AskScreen } from "./screens/AskScreen";
import { SavedScreen } from "./screens/SavedScreen";
import { SettingsScreen } from "./screens/SettingsScreen";
import { EvaluationHistory } from "./screens/evaluation/EvaluationHistory";
import { EvaluationReview } from "./screens/evaluation/EvaluationReview";
import { EvaluationProgress } from "./screens/evaluation/EvaluationProgress";
import { EvaluationSetup } from "./screens/evaluation/EvaluationSetup";

function screen(path: Path) {
  const it = itemOf(path);
  if (it)
    return (
      <EvaluationReview key={`${it.runId}/${it.itemId}`} runId={it.runId} itemId={it.itemId} />
    );
  const runId = runIdOf(path);
  if (runId) return <EvaluationProgress key={runId} runId={runId} />;
  switch (path) {
    case "/saved":
      return <SavedScreen />;
    case "/settings":
      return <SettingsScreen />;
    case "/evaluations":
      return <EvaluationHistory />;
    case "/evaluations/new":
      return <EvaluationSetup />;
    default:
      return <AskScreen />;
  }
}

export function App() {
  return <Shell render={screen} />;
}
