// Pages that show no live data (placeholders, 404): only keep the sidebar's
// server light truthful.
import { watchServerHealth } from "./core.js";

watchServerHealth();
