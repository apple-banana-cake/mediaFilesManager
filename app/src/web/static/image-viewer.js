import {bindDetailDismiss} from '/controls.js';

export function createImageViewer(dialog) {
  const viewport = dialog.querySelector('#lightbox-content');
  const output = dialog.querySelector('output');
  let image, rotatedFrame, angle, scale, fit, drag;

  function orientedSize() {
    if (angle % 180) return {width: image.naturalHeight, height: image.naturalWidth};
    return {width: image.naturalWidth, height: image.naturalHeight};
  }

  function fitScale() {
    // Use the space after scrollbars disappear at fit, including when zoomed in.
    const {width, height} = viewport.getBoundingClientRect();
    const size = orientedSize();
    return Math.min(1, (width - 24) / size.width, (height - 24) / size.height);
  }

  function resize(value, point) {
    if (!image?.naturalWidth) return;
    const pane = viewport.getBoundingClientRect();
    const x = point?.clientX ?? pane.left + viewport.clientWidth / 2;
    const y = point?.clientY ?? pane.top + viewport.clientHeight / 2;
    const before = image.getBoundingClientRect();
    const fraction = (value, start, length) => Math.max(0, Math.min(1, (value - start) / (length || 1)));
    const fractionX = fraction(x, before.left, before.width);
    const fractionY = fraction(y, before.top, before.height);
    scale = Math.max(Math.min(.1, fitScale()), Math.min(8, value));
    image.style.width = Math.max(1, image.naturalWidth * scale) + 'px';
    if (rotatedFrame) {
      const size = orientedSize();
      rotatedFrame.style.width = size.width * scale + 'px';
      rotatedFrame.style.height = size.height * scale + 'px';
    }
    const after = image.getBoundingClientRect();
    viewport.scrollLeft += after.left + after.width * fractionX - x;
    viewport.scrollTop += after.top + after.height * fractionY - y;
    output.value = Math.round(scale * 100) + '%';
  }

  function resizeToFit() {
    if (fit && image?.naturalWidth) resize(fitScale());
  }

  function zoomWithWheel(event) {
    if (!(event.ctrlKey || event.metaKey) || !image?.naturalWidth) return;
    event.preventDefault();
    fit = false;
    const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? viewport.clientHeight : 1;
    resize(scale * Math.exp(Math.max(-1, Math.min(1, -event.deltaY * unit / 450))), event);
  }
  dialog.addEventListener('click', event => {
    const action = event.target.closest('[data-image-zoom]')?.dataset.imageZoom;
    if (!action || !image?.naturalWidth) return;
    fit = action === 'fit';
    if (fit) resizeToFit();
    else resize(action === 'actual' ? 1 : scale * (action === 'in' ? 1.25 : .8));
  });
  viewport.addEventListener('pointerdown', event => {
    if (event.target !== image || event.pointerType !== 'mouse' || event.button !== 0) return;
    drag = {x:event.clientX, y:event.clientY, left:viewport.scrollLeft, top:viewport.scrollTop};
    image.setPointerCapture(event.pointerId);
  });
  viewport.addEventListener('pointermove', event => {
    if (!drag) return;
    viewport.scrollTo(drag.left + drag.x - event.clientX, drag.top + drag.y - event.clientY);
  });
  viewport.addEventListener('lostpointercapture', () => { drag = null; });
  // The dialog fills the window. Observing its scroll container here would
  // feed scrollbar changes caused by fitting straight back into another fit.
  window.addEventListener('resize', resizeToFit);
  bindDetailDismiss(dialog, () => dialog.close(), viewport);
  dialog.querySelector('#lightbox-close').onclick = () => dialog.close();
  dialog.addEventListener('close', () => {
    window.removeEventListener('wheel', zoomWithWheel, true);
    image = rotatedFrame = drag = null;
    viewport.replaceChildren();
  });

  return source => {
    image = new Image();
    image.alt = source.alt;
    image.draggable = false;
    image.onload = resizeToFit;
    scale = 1;
    fit = true;
    output.value = '';
    angle = Number(source.dataset.viewRotation || 0);
    rotatedFrame = null;
    if (angle) {
      rotatedFrame = document.createElement('div');
      rotatedFrame.className = 'lightbox-rotated-frame';
      image.style.transform = 'translate(-50%,-50%) rotate(' + angle + 'deg)';
      rotatedFrame.append(image);
    }
    viewport.replaceChildren(rotatedFrame || image);
    // Capture over the whole modal, including a large scrolled/composited image.
    window.addEventListener('wheel', zoomWithWheel, {capture:true, passive:false});
    dialog.showModal();
    image.src = source.currentSrc || source.src;
  };
}
