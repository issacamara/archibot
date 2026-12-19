import "./styles.css";
import { Shell } from "./layout/Shell";
import { AskScreen } from "./screens/AskScreen";
import { SavedScreen } from "./screens/SavedScreen";

export function App() {
  return <Shell screens={{ "/": <AskScreen />, "/saved": <SavedScreen /> }} />;
}
