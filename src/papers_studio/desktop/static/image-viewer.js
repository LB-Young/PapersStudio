// Delegate to handle both restored messages and newly rendered Markdown.
(() => {
  const viewer = document.getElementById("imageViewer");
  const stage = viewer.querySelector(".image-stage");
  const image = stage.querySelector("img");
  const fit = document.getElementById("imageFit");
  const minus = document.getElementById("imageMinus");
  const plus = document.getElementById("imagePlus");
  let scale = 1;
  let drag;

  function zoom(value, x = stage.clientWidth / 2, y = stage.clientHeight / 2) {
    const next = Math.max(1, Math.min(8, value));
    const width = Math.min(stage.clientWidth, stage.clientHeight * image.naturalWidth / image.naturalHeight);
    // Keep the point under the pointer fixed as the image grows past the viewport.
    const bounds = image.getBoundingClientRect();
    const ratio = next / scale;
    image.style.width = width * next + "px";
    stage.scrollLeft = (x - bounds.left) * ratio - x;
    stage.scrollTop = (y - bounds.top) * ratio - y;
    scale = next;
    fit.textContent = Math.round(scale * 100) + "%";
    minus.disabled = scale === 1;
    plus.disabled = scale === 8;
    image.classList.toggle("zoomed", scale > 1);
  }

  function openImage(event) {
    const source = event.target.closest("img.paper-img");
    if (!source || !source.naturalWidth) return;
    event.preventDefault();
    image.alt = source.alt;
    image.src = source.currentSrc || source.src;
    viewer.showModal();
    if (image.naturalWidth) zoom(1);
  }

  document.addEventListener("click", openImage);
  document.addEventListener("keydown", event => {
    if (event.key === "Enter" || event.key === " ") openImage(event);
  });
  image.addEventListener("load", () => zoom(1));
  window.addEventListener("resize", () => {
    if (viewer.open && image.naturalWidth) zoom(1);
  });
  document.getElementById("imageClose").onclick = () => viewer.close();
  viewer.addEventListener("close", () => {
    drag = null;
    image.removeAttribute("src");
  });
  stage.onclick = event => {
    if (event.target === stage) viewer.close();
  };
  minus.onclick = () => zoom(scale / 1.5);
  plus.onclick = () => zoom(scale * 1.5);
  fit.onclick = () => zoom(1);
  image.ondblclick = event => zoom(scale > 1 ? 1 : 2, event.clientX, event.clientY);
  stage.addEventListener("wheel", event => {
    event.preventDefault();
    if (event.deltaY) zoom(scale * (event.deltaY < 0 ? 1.12 : 1 / 1.12), event.clientX, event.clientY);
  }, { passive: false });
  image.onpointerdown = event => {
    if (scale <= 1 || event.button !== 0 || !event.isPrimary) return;
    image.setPointerCapture(event.pointerId);
    drag = { id: event.pointerId, x: event.clientX + stage.scrollLeft, y: event.clientY + stage.scrollTop };
  };
  image.onpointermove = event => {
    if (drag?.id !== event.pointerId) return;
    stage.scrollLeft = drag.x - event.clientX;
    stage.scrollTop = drag.y - event.clientY;
  };
  image.onlostpointercapture = () => { drag = null; };
})();
