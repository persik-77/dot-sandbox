import React, {useState} from "react";
import {createRoot} from "react-dom/client";

function App() {
  const [answer,set] = useState("—");
  async function submit(event) {
    event.preventDefault();
    const n = Number(event.currentTarget.elements.valueInput.value);
    try {
      const response = await fetch("/double?n=" + encodeURIComponent(n));
      if (!response.ok) throw new Error();
      set((await response.json()).answer);
    } catch { set("Check the API and enter a whole number"); }
  }
  return <form onSubmit={submit}><h1>Double a number</h1>
    <label>Number <input type="number" min="0" max="999999" name="valueInput" required /></label>
    <button>Calculate</button><output aria-live="polite">{answer}</output></form>;
}
createRoot(document.getElementById("root")).render(<App/>);
