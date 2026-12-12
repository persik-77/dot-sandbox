import React, {useState} from "react";
import {createRoot} from "react-dom/client";

function App() {
  const [answer,set] = useState("—");
  async function submit(event) {
    event.preventDefault();
    const n = Number(event.currentTarget.elements.valueInput.value);
    set(2*n);
  }
  return <form onSubmit={submit}><h1>Double a number</h1>
    <label>Number <input type="number" min="0" max="999999" name="valueInput" required /></label>
    <button>Calculate</button><output aria-live="polite">{answer}</output></form>;
}
createRoot(document.getElementById("root")).render(<App/>);
