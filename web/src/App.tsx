import "./styles.css";
import { Shell } from "./layout/Shell";
import { AskScreen } from "./screens/AskScreen";
import { SavedScreen } from "./screens/SavedScreen";
import { SettingsScreen } from "./screens/SettingsScreen";

export function App() {
  return (
    <Shell
      screens={{ "/": <AskScreen />, "/saved": <SavedScreen />, "/settings": <SettingsScreen /> }}
    />
  );
}
