import "@agent-loom/chat-ui/styles.css";
import "@xterm/xterm/css/xterm.css";
import "./styles/index.css";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";

const root = document.getElementById("root");
if (!root) throw new Error("#root element not found");
createRoot(root).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
