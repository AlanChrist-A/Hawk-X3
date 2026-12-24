// Only for the rupee sign: the other two fonts do not have it.
// Fonts are part of the build, so the page asks no other website for anything.
import "@fontsource-variable/atkinson-hyperlegible-next";
import "@fontsource-variable/martian-mono/standard.css";
import "@fontsource/b612/latin-400.css";
import "@fontsource/b612/latin-700.css";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import "./style.css";

// index.html has an empty box with id "root". React puts the whole page into it.
createRoot(document.getElementById("root")!).render(<App />);
