/* The theme opens a group of the phone menu with a label. This tells a screen reader that it is a button, and whether it is open. */
for (const label of document.querySelectorAll('label.md-nav__link[tabindex="0"]')) {
  const box = document.getElementById(label.htmlFor);
  const say = () => label.setAttribute("aria-expanded", box.checked);
  label.setAttribute("role", "button");
  box.addEventListener("change", say);
  label.addEventListener("click", () => setTimeout(say));
  label.addEventListener("keydown", (event) => {
    if (event.key === " ") {
      event.preventDefault();
      label.click();
    }
  });
  say();
}
