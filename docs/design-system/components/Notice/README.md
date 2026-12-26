Something needs care (`warn`) or went wrong (`bad`). It stays until the reason is gone.

- What is wrong, what it means, what to do: two sentences and a link or button.
- The cautions of a run start with one of three levels: "Do not use yet", "Read with care", "Good to know". At most three are in sight, the most serious first, and the others are folded with their number: "9 more notes". `notesOf(run)` does this.
- There is no green notice. Success is the result itself.
- Not for tips: those are the hint of a field. Not for the target: that is gold.
- In code: `notice("warn" | "bad", text, ...more)`; errors of the server through `problem(error)`.
