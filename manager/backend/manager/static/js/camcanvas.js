// SPDX-FileCopyrightText: (C) 2024 - 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/**
 * @file camcanvas.js
 * @description This file defines the CamCanvas class for displaying video frames.
 */

"use strict";

import {
  CALIBRATION_BACKGROUND_COLOR,
  CALIBRATION_DIAGNOSTIC_OUTLINE_COLOR,
  CALIBRATION_DIAGNOSTIC_RING_COLOR,
  CALIBRATION_POINT_COLORS,
  CALIBRATION_POINT_SCALE,
  CAMERA_SCALE_FACTOR,
  MAX_CALIBRATION_POINTS,
} from "/static/js/constants.js";

class CamCanvas {
  constructor(canvas, initialImageSrc, onLoad) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.image = new Image();

    this.calibrationPoints = [];
    this.calibrationPointNames = [];
    for (let i = 0; i < MAX_CALIBRATION_POINTS; i++) {
      this.calibrationPointNames.push(`p${i}`);
    }
    this.calibrationPointSize = 0;
    this.calibrationPointDiagnostics = new Map();
    // Display-only mapping of stored points into a moved PTZ frame; null = identity.
    this.pointMapper = null;
    this.pointsVisible = true;

    this.camScaleFactor = CAMERA_SCALE_FACTOR;
    this.scale = 1;
    this.panX = 0;
    this.panY = 0;
    this.isPanning = false;
    this.isDragging = false;
    this.startX = 0;
    this.startY = 0;
    this.draggingPoint = null;
    this.calibrationUpdated = false;
    this.pointEdited = false;
    this.viewInitialized = false;
    this.userAdjustedView = false;
    this.lastImageWidth = 0;
    this.lastImageHeight = 0;

    this.initializeEventListeners();
    this.#observePaneResize();
    this.updateImageSrc(initialImageSrc, onLoad);
  }

  getImageSize() {
    return [this.image.width, this.image.height];
  }

  initializeEventListeners() {
    this.canvas.addEventListener("mousedown", (event) =>
      this.onMouseDown(event),
    );
    this.canvas.addEventListener("mousemove", (event) =>
      this.onMouseMove(event),
    );
    this.canvas.addEventListener("mouseup", (event) => this.onMouseUp(event));
    this.canvas.addEventListener("mouseleave", (event) =>
      this.onMouseUp(event),
    );
    this.canvas.addEventListener("wheel", (event) => this.onWheel(event));
    this.canvas.addEventListener("dblclick", (event) => this.onDblClick(event));
    this.canvas.addEventListener("contextmenu", (event) =>
      this.onRightClick(event),
    );
  }

  #observePaneResize() {
    if (typeof ResizeObserver === "undefined") {
      return;
    }
    this.resizeObserver = new ResizeObserver(() => {
      if (!this.image.width) {
        return;
      }
      this.#refitToPane();
    });
    this.resizeObserver.observe(this.canvas);
    const pane = this.canvas.closest(".cal-pane-viewport");
    if (pane && pane !== this.canvas) {
      this.resizeObserver.observe(pane);
    }
  }

  #paneSize() {
    return [this.canvas.clientWidth || 0, this.canvas.clientHeight || 0];
  }

  #computeFitScale() {
    const [paneW, paneH] = this.#paneSize();
    if (!paneW || !paneH || !this.image.width || !this.image.height) {
      return CAMERA_SCALE_FACTOR;
    }
    return Math.min(paneW / this.image.width, paneH / this.image.height) * 0.96;
  }

  #updatePointSize() {
    const [paneW, paneH] = this.#paneSize();
    const basis = Math.min(paneW || 1, paneH || 1);
    this.calibrationPointSize = (basis * CALIBRATION_POINT_SCALE) / this.scale;
  }

  #centerImage() {
    const [paneW, paneH] = this.#paneSize();
    const displayW = this.image.width * this.camScaleFactor * this.scale;
    const displayH = this.image.height * this.camScaleFactor * this.scale;
    this.panX = (paneW - displayW) / 2;
    this.panY = (paneH - displayH) / 2;
  }

  #refitToPane() {
    const [paneW, paneH] = this.#paneSize();
    if (!paneW || !paneH) {
      return;
    }
    const oldFactor = this.camScaleFactor;
    const oldW = this.canvas.width;
    const oldH = this.canvas.height;
    this.camScaleFactor = this.#computeFitScale();
    this.#updatePointSize();

    // Layout can settle after first paint (esp. calibrate embed iframe).
    // Re-center until the user pans/zooms; otherwise preserve their view.
    if (!this.userAdjustedView) {
      this.#centerImage();
    } else if (oldFactor > 0 && oldW > 0 && oldH > 0) {
      const ratio = this.camScaleFactor / oldFactor;
      this.panX = paneW / 2 - (oldW / 2 - this.panX) * ratio;
      this.panY = paneH / 2 - (oldH / 2 - this.panY) * ratio;
    } else {
      this.#centerImage();
    }
    this.drawImage();
  }

  #scheduleCenterSettle() {
    const recenter = () => {
      if (this.userAdjustedView || !this.image.width) {
        return;
      }
      const [paneW, paneH] = this.#paneSize();
      if (!paneW || !paneH) {
        return;
      }
      this.camScaleFactor = this.#computeFitScale();
      this.#updatePointSize();
      this.#centerImage();
      this.drawImage();
    };
    requestAnimationFrame(() => {
      requestAnimationFrame(recenter);
    });
    // Embed/iframe and font/layout shifts often finish after the first frames.
    window.setTimeout(recenter, 50);
    window.setTimeout(recenter, 200);
    window.setTimeout(recenter, 600);
  }

  #getImageCoordinates(x, y) {
    const mouseX = x - this.canvas.getBoundingClientRect().left;
    const mouseY = y - this.canvas.getBoundingClientRect().top;
    const imageX = (mouseX - this.panX) / (this.scale * this.camScaleFactor);
    const imageY = (mouseY - this.panY) / (this.scale * this.camScaleFactor);
    return [imageX, imageY];
  }

  // Stored points cannot be edited while they are shown at a mapped position.
  arePointsLocked() {
    return this.pointMapper !== null || !this.pointsVisible;
  }

  #getDisplayPosition(point) {
    return this.pointMapper === null
      ? [point.x, point.y]
      : this.pointMapper(point.x, point.y);
  }

  /**
   * Sets how stored calibration points are displayed; the stored points do not change.
   * @param {Function|null} mapper - (x, y) => [x, y] or null if hidden; null for none.
   * @param {boolean} visible - Whether the points are drawn.
   */
  setPointMapper(mapper, visible) {
    this.pointMapper = mapper;
    this.pointsVisible = visible;
    if (this.arePointsLocked()) {
      this.isDragging = false;
      this.draggingPoint = null;
    }
    // A new frame that is still decoding would be drawn blank; its onload redraws.
    if (this.image.complete && this.image.naturalWidth > 0) {
      this.drawImage();
    }
  }

  // Find the calibration point that intersects with the given point
  #findPointIntersection(x, y) {
    if (this.arePointsLocked()) {
      return null;
    }
    const [imageX, imageY] = this.#getImageCoordinates(x, y);
    for (const point of this.calibrationPoints) {
      const distance = Math.sqrt(
        (point.x - imageX) ** 2 + (point.y - imageY) ** 2,
      );
      if (distance * this.camScaleFactor <= this.calibrationPointSize / 2) {
        return point;
      }
    }
    return null;
  }

  #isPointInBounds(x, y) {
    return x >= 0 && x < this.image.width && y >= 0 && y < this.image.height;
  }

  // Interaction Handlers

  onMouseDown(event) {
    this.startX = event.clientX - this.panX;
    this.startY = event.clientY - this.panY;

    const point = this.#findPointIntersection(event.clientX, event.clientY);
    if (point) {
      this.isDragging = true;
      this.draggingPoint = point;
    } else {
      this.isPanning = true;
    }
  }

  onMouseMove(event) {
    if (this.isPanning) {
      this.panX = event.clientX - this.startX;
      this.panY = event.clientY - this.startY;
      this.userAdjustedView = true;
      this.drawImage();
    } else if (this.isDragging) {
      [this.draggingPoint.x, this.draggingPoint.y] = this.#getImageCoordinates(
        event.clientX,
        event.clientY,
      );
      this.calibrationUpdated = true;
      this.pointEdited = true;
      this.drawImage();
    }
  }

  onMouseUp(event) {
    // Prevent context menu from appearing in edge browser
    event.preventDefault();

    this.isPanning = false;
    this.isDragging = false;
    this.draggingPoint = null;
  }

  onWheel(event) {
    event.preventDefault();
    // Define a constant zoom factor
    const zoomFactor = 1.1;
    const mouseX = event.clientX - this.canvas.getBoundingClientRect().left;
    const mouseY = event.clientY - this.canvas.getBoundingClientRect().top;

    const previousScale = this.scale;
    if (event.deltaY < 0) {
      // Zoom in
      this.scale *= zoomFactor;
    } else {
      // Zoom out
      this.scale /= zoomFactor;
    }
    // Prevent zooming out too much
    this.scale = Math.max(0.1, this.scale);

    // Calculate the scaling factor
    const scaleFactor = this.scale / previousScale;

    // Adjust pan values to keep the mouse position fixed
    this.panX = mouseX - (mouseX - this.panX) * scaleFactor;
    this.panY = mouseY - (mouseY - this.panY) * scaleFactor;
    this.userAdjustedView = true;

    this.#updatePointSize();
    this.drawImage();
  }

  onDblClick(event) {
    event.preventDefault();
    if (this.arePointsLocked()) {
      return;
    }
    const [imageX, imageY] = this.#getImageCoordinates(
      event.clientX,
      event.clientY,
    );
    if (this.#isPointInBounds(imageX, imageY)) {
      this.addCalibrationPoint(imageX, imageY);
      this.drawImage();
    }
  }

  onRightClick(event) {
    event.preventDefault();

    const point = this.#findPointIntersection(event.clientX, event.clientY);
    if (point) {
      this.calibrationPoints = this.calibrationPoints.filter(
        (p) => p !== point,
      );
      this.calibrationUpdated = true;
      this.calibrationPointNames.push(point.name);
      this.calibrationPointNames.sort((a, b) => {
        const numA = parseInt(a.replace(/\D/g, ""));
        const numB = parseInt(b.replace(/\D/g, ""));
        return numA - numB;
      });
      this.calibrationUpdated = true;
      this.pointEdited = true;
      this.drawImage();
    }
  }

  // Image drawing functions

  drawImage() {
    const [width, height] = this.#paneSize();
    if (!width || !height) {
      return;
    }

    this.canvas.width = width;
    this.canvas.height = height;
    this.ctx.fillStyle = CALIBRATION_BACKGROUND_COLOR;
    this.ctx.fillRect(0, 0, width, height);

    if (!this.image.width || !this.image.height) {
      return;
    }

    const displayW = this.image.width * this.camScaleFactor;
    const displayH = this.image.height * this.camScaleFactor;

    this.ctx.save();
    this.ctx.translate(this.panX, this.panY);
    this.ctx.scale(this.scale, this.scale);
    this.ctx.drawImage(this.image, 0, 0, displayW, displayH);
    for (const point of this.pointsVisible ? this.calibrationPoints : []) {
      const position = this.#getDisplayPosition(point);
      if (position === null) {
        continue;
      }
      this.drawPoint(
        position[0] * this.camScaleFactor,
        position[1] * this.camScaleFactor,
        point.color,
        point.name,
        this.calibrationPointDiagnostics.get(point.name) || null,
      );
    }
    this.ctx.restore();
  }

  handleImageLoad() {
    // Stored points are in image pixels; keep them on the same feature when the stream resolution changes.
    const size = this.getImageSize();
    if (this.previousImageSize) {
      for (const point of this.calibrationPoints) {
        point.x *= size[0] / this.previousImageSize[0];
        point.y *= size[1] / this.previousImageSize[1];
      }
    }
    this.previousImageSize = size;

    const [paneW, paneH] = this.#paneSize();
    if (!paneW || !paneH) {
      requestAnimationFrame(() => this.handleImageLoad());
      return;
    }

    const resolutionChanged =
      this.image.width !== this.lastImageWidth ||
      this.image.height !== this.lastImageHeight;
    const previousFactor = this.camScaleFactor;

    this.camScaleFactor = this.#computeFitScale();
    this.#updatePointSize();

    if (!this.viewInitialized) {
      // First frame: fit and center once, then re-center after layout settles.
      this.#centerImage();
      this.viewInitialized = true;
      this.#scheduleCenterSettle();
    } else if (!this.userAdjustedView) {
      // Live frames and resolution changes before any user pan/zoom:
      // keep the whole image fitted and centered.
      this.#centerImage();
    } else if (resolutionChanged && previousFactor > 0) {
      // Keep the same view center when the stream resolution changes.
      const ratio = this.camScaleFactor / previousFactor;
      this.panX = paneW / 2 - (paneW / 2 - this.panX) * ratio;
      this.panY = paneH / 2 - (paneH / 2 - this.panY) * ratio;
    }
    // User-adjusted view + same resolution: preserve pan/zoom and only redraw.

    this.lastImageWidth = this.image.width;
    this.lastImageHeight = this.image.height;
    this.drawImage();
  }

  updateImageSrc(base64Image, onLoad) {
    this.image.onload = () => {
      this.handleImageLoad();
      onLoad?.();
    };
    this.image.src = base64Image;
  }

  resetCameraView() {
    this.scale = 1;
    this.userAdjustedView = false;
    this.camScaleFactor = this.#computeFitScale();
    this.#updatePointSize();
    this.#centerImage();
    this.viewInitialized = true;
    this.drawImage();
    this.#scheduleCenterSettle();
  }

  // Calibration Point functions

  drawPoint(x, y, color, name, diagnostic = null) {
    const size = this.calibrationPointSize;
    const radius = size / 2;

    this.ctx.fillStyle = color;
    this.ctx.beginPath();
    this.ctx.arc(x, y, radius, 0, Math.PI * 2);
    this.ctx.fill();

    if (diagnostic) {
      // Shape + black/white contrast: readable on any identity fill color.
      const isRejected = diagnostic === "rejected";
      const ringRadius = radius + Math.max(3, size * 0.35);
      const lineWidth = Math.max(2.5, size * 0.28);
      const dash = Math.max(4, size * 0.45);
      const gap = Math.max(3, size * 0.3);

      this.ctx.save();
      this.ctx.lineCap = "butt";
      this.ctx.setLineDash([]);
      this.ctx.strokeStyle = CALIBRATION_DIAGNOSTIC_OUTLINE_COLOR;
      this.ctx.lineWidth = lineWidth + 2.5;
      this.ctx.beginPath();
      this.ctx.arc(x, y, ringRadius, 0, Math.PI * 2);
      this.ctx.stroke();

      this.ctx.strokeStyle = CALIBRATION_DIAGNOSTIC_RING_COLOR;
      this.ctx.lineWidth = lineWidth;
      if (!isRejected) {
        this.ctx.setLineDash([dash, gap]);
      }
      this.ctx.beginPath();
      this.ctx.arc(x, y, ringRadius, 0, Math.PI * 2);
      this.ctx.stroke();
      this.ctx.setLineDash([]);

      if (isRejected) {
        const arm = radius * 0.9;
        this.ctx.lineCap = "round";
        this.ctx.strokeStyle = CALIBRATION_DIAGNOSTIC_RING_COLOR;
        this.ctx.lineWidth = Math.max(4, size * 0.38);
        this.ctx.beginPath();
        this.ctx.moveTo(x - arm, y - arm);
        this.ctx.lineTo(x + arm, y + arm);
        this.ctx.moveTo(x + arm, y - arm);
        this.ctx.lineTo(x - arm, y + arm);
        this.ctx.stroke();
        this.ctx.strokeStyle = CALIBRATION_DIAGNOSTIC_OUTLINE_COLOR;
        this.ctx.lineWidth = Math.max(2, size * 0.22);
        this.ctx.beginPath();
        this.ctx.moveTo(x - arm, y - arm);
        this.ctx.lineTo(x + arm, y + arm);
        this.ctx.moveTo(x + arm, y - arm);
        this.ctx.lineTo(x - arm, y + arm);
        this.ctx.stroke();
      }
      this.ctx.restore();
    }

    this.ctx.font = `${Math.max(12, size)}px Arial`;
    this.ctx.fillStyle = "black";
    this.ctx.fillText(name, x + size / 2, y - size / 2);
  }

  addCalibrationPoint(x, y) {
    const name = this.calibrationPointNames.shift();
    const number = parseInt(name.replace(/\D/g, ""));
    this.calibrationPoints.push({
      x: x,
      y: y,
      color: CALIBRATION_POINT_COLORS[number % CALIBRATION_POINT_COLORS.length],
      name: name,
    });
    this.calibrationUpdated = true;
    this.pointEdited = true;
  }

  clearCalibrationPoints() {
    this.calibrationPoints = [];
    this.calibrationPointNames = [];
    for (let i = 0; i < MAX_CALIBRATION_POINTS; i++) {
      this.calibrationPointNames.push(`p${i}`);
    }
    this.calibrationUpdated = true;
    this.pointEdited = true;
  }

  consumePointEdit() {
    const edited = this.pointEdited;
    this.pointEdited = false;
    return edited;
  }

  getCalibrationPoints() {
    return this.calibrationPoints
      .sort((a, b) => {
        const numA = parseInt(a.name.replace(/\D/g, ""));
        const numB = parseInt(b.name.replace(/\D/g, ""));
        return numA - numB;
      })
      .reduce((acc, point) => {
        acc[point.name] = [point.x, point.y];
        return acc;
      }, {});
  }

  setCalibrationPointDiagnostics(rejectedNames, highErrorNames) {
    this.calibrationPointDiagnostics = new Map();
    rejectedNames.forEach((name) =>
      this.calibrationPointDiagnostics.set(name, "rejected"),
    );
    highErrorNames.forEach((name) => {
      if (!this.calibrationPointDiagnostics.has(name)) {
        this.calibrationPointDiagnostics.set(name, "high-error");
      }
    });
    this.drawImage();
  }
}

export { CamCanvas };
