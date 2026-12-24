// Only for the rupee sign: the other two fonts do not have it.
import "@fontsource-variable/atkinson-hyperlegible-next";
import "@fontsource-variable/martian-mono/standard.css";
import "@fontsource/b612/latin-400.css";
import "@fontsource/b612/latin-700.css";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import "./style.css";

createRoot(document.getElementById("root")!).render(<App />);
