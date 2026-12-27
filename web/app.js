import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { STLLoader } from "three/addons/loaders/STLLoader.js";

const fileInput = document.querySelector("#igc-file");
const dropzone = document.querySelector("#dropzone");
const selectedFile = document.querySelector("#selected-file");
const fileName = document.querySelector("#file-name");
const removeFile = document.querySelector("#remove-file");
const plaqueChoiceInputs = document.querySelectorAll('input[name="plaque-choice"]');
const plaqueOptions = document.querySelector("#plaque-options");
const includeCustom = document.querySelector("#include-custom");
const customText = document.querySelector("#custom-text");
const generateButton = document.querySelector("#generate");
const buttonLabel = document.querySelector("#button-label");
const errorMessage = document.querySelector("#error-message");
const progress = document.querySelector("#progress");
const progressLabel = document.querySelector("#progress-label");
const emptyPreview = document.querySelector("#empty-preview");
const canvasWrap = document.querySelector("#canvas-wrap");
const previewHint = document.querySelector("#preview-hint");
const previewCaption = document.querySelector("#preview-caption");
const previewTag = document.querySelector("#preview-tag");
const modelStats = document.querySelector("#model-stats");
const dimensions = document.querySelector("#dimensions");
const fixCount = document.querySelector("#fix-count");
const downloadButton = document.querySelector("#download");
const printNote = document.querySelector("#print-note");

let chosenFile = null;
let selectedFileReady = false;
let plaqueChoice = null;
let isGenerating = false;
let renderer = null;
let resizeObserver = null;
let controls = null;
let animationFrame = null;
let currentModelGeometries = [];
let currentModelMaterials = [];

async function chooseFile(file) {
  errorMessage.hidden = true;
  if (!file) return;
  if (!file.name.toLowerCase().endsWith(".igc")) {
    showError("Escolha um arquivo com extensão .igc.");
    return;
  }
  if (file.size > 15 * 1024 * 1024) {
    showError("O arquivo excede o limite de 15 MB.");
    return;
  }
  chosenFile = file;
  selectedFileReady = false;
  updateGenerateButton();
  fileName.textContent = file.name;
  selectedFile.hidden = false;
  dropzone.hidden = true;
  try {
    const metadata = parseIgcMetadata(await file.text());
    if (chosenFile !== file) return;
    for (const [field, value] of Object.entries(metadata)) {
      document.querySelector(`[data-value="${field}"]`).value = value;
    }
    selectedFileReady = true;
    updateGenerateButton();
  } catch {
    showError("Não foi possível ler o arquivo selecionado.");
  }
}

function clearFile() {
  chosenFile = null;
  selectedFileReady = false;
  fileInput.value = "";
  selectedFile.hidden = true;
  dropzone.hidden = false;
  errorMessage.hidden = true;
  updateGenerateButton();
}

function updateGenerateButton() {
  generateButton.disabled =
    isGenerating || !chosenFile || !selectedFileReady || !plaqueChoice;
}

function showError(message) {
  errorMessage.textContent = message;
  errorMessage.hidden = false;
}

fileInput.addEventListener("change", () => chooseFile(fileInput.files[0]));
removeFile.addEventListener("click", clearFile);
for (const input of plaqueChoiceInputs) {
  input.addEventListener("change", () => {
    plaqueChoice = input.value;
    plaqueOptions.hidden = plaqueChoice !== "yes";
    updateGenerateButton();
  });
}
includeCustom.addEventListener("change", () => {
  customText.disabled = !includeCustom.checked;
  if (includeCustom.checked) customText.focus();
});

for (const eventName of ["dragenter", "dragover"]) {
  dropzone.addEventListener(eventName, (event) => {
    event.preventDefault();
    dropzone.classList.add("drag-over");
  });
}
for (const eventName of ["dragleave", "drop"]) {
  dropzone.addEventListener(eventName, (event) => {
    event.preventDefault();
    dropzone.classList.remove("drag-over");
  });
}
dropzone.addEventListener("drop", (event) => chooseFile(event.dataTransfer.files[0]));

generateButton.addEventListener("click", async () => {
  if (!chosenFile || !selectedFileReady || !plaqueChoice) return;
  errorMessage.hidden = true;
  isGenerating = true;
  updateGenerateButton();
  progress.hidden = false;
  progressLabel.textContent = "Lendo seu arquivo de voo...";
  buttonLabel.textContent = "Gerando...";

  try {
    progressLabel.textContent = "Construindo o relevo 3D. Isso pode levar alguns minutos...";
    const response = await fetch("/api/generate", {
      method: "POST",
      headers: {
        "Content-Type": "application/octet-stream",
        "X-Filename": encodeURIComponent(chosenFile.name),
        "X-Plaque-Options": encodeURIComponent(JSON.stringify({
          enabled: plaqueChoice === "yes",
          fields: [...document.querySelectorAll("[data-field]:checked")].map((input) => input.dataset.field),
          values: Object.fromEntries(
            [...document.querySelectorAll("[data-value]")].map((input) => [
              input.dataset.value,
              input.value,
            ]),
          ),
          include_custom: includeCustom.checked,
          custom_text: customText.value,
        })),
      },
      body: chosenFile,
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Não foi possível gerar o modelo.");
    await showModel(result);
  } catch (error) {
    showError(error.message || "Não foi possível gerar o modelo. Confira a conexão e tente novamente.");
  } finally {
    progress.hidden = true;
    buttonLabel.textContent = "Gerar meu modelo";
    isGenerating = false;
    updateGenerateButton();
  }
});

async function showModel(model) {
  previewCaption.textContent = "Gire e aproxime para explorar seu relevo.";
  previewTag.textContent = "MODELO PRONTO";
  emptyPreview.hidden = true;
  canvasWrap.hidden = false;
  previewHint.hidden = false;
  modelStats.hidden = false;
  downloadButton.hidden = false;
  printNote.hidden = false;
  dimensions.textContent = model.dimensions_mm.map((value) => `${value.toFixed(0)} mm`).join(" × ");
  fixCount.textContent = `${model.fix_count.toLocaleString("pt-BR")} pontos`;
  downloadButton.href = model.download_url;

  const [terrainResponse, trackResponse] = await Promise.all([
    fetch(model.terrain_preview_url),
    fetch(model.track_preview_url),
  ]);
  if (!terrainResponse.ok || !trackResponse.ok) {
    throw new Error("Não foi possível carregar a prévia 3D.");
  }
  const loader = new STLLoader();
  const [terrainGeometry, trackGeometry] = await Promise.all([
    terrainResponse.arrayBuffer().then((data) => loader.parse(data)),
    trackResponse.arrayBuffer().then((data) => loader.parse(data)),
  ]);
  const geometries = [terrainGeometry, trackGeometry];
  for (const geometry of geometries) {
    geometry.computeVertexNormals();
    geometry.rotateX(-Math.PI / 2);
    geometry.computeBoundingBox();
  }
  const bounds = terrainGeometry.boundingBox.clone().union(trackGeometry.boundingBox);
  const center = bounds.getCenter(new THREE.Vector3());
  for (const geometry of geometries) {
    geometry.translate(-center.x, -center.y, -center.z);
  }

  if (renderer) {
    cancelAnimationFrame(animationFrame);
    controls?.dispose();
    resizeObserver?.disconnect();
    renderer.dispose();
    currentModelGeometries.forEach((geometry) => geometry.dispose());
    currentModelMaterials.forEach((material) => material.dispose());
    canvasWrap.replaceChildren();
  }

  const scene = new THREE.Scene();
  scene.background = new THREE.Color("#eef1eb");
  const camera = new THREE.PerspectiveCamera(36, 1, 0.1, 5000);
  const terrainMaterial = new THREE.MeshStandardMaterial({
    color: "#6d9477",
    roughness: 0.72,
    metalness: 0.02,
    side: THREE.DoubleSide,
  });
  const trackMaterial = new THREE.MeshStandardMaterial({
    color: "#c18752",
    roughness: 0.62,
    metalness: 0.02,
    side: THREE.DoubleSide,
  });
  currentModelGeometries = geometries;
  currentModelMaterials = [terrainMaterial, trackMaterial];
  scene.add(
    new THREE.Mesh(terrainGeometry, terrainMaterial),
    new THREE.Mesh(trackGeometry, trackMaterial),
  );
  scene.add(new THREE.HemisphereLight("#ffffff", "#829080", 2.2));

  const keyLight = new THREE.DirectionalLight("#fff5df", 3);
  keyLight.position.set(-180, 260, 200);
  scene.add(keyLight);
  const fillLight = new THREE.DirectionalLight("#d5e0dc", 1.2);
  fillLight.position.set(170, 100, -130);
  scene.add(fillLight);

  const activeRenderer = new THREE.WebGLRenderer({ antialias: true, alpha: false });
  activeRenderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
  activeRenderer.outputColorSpace = THREE.SRGBColorSpace;
  activeRenderer.toneMapping = THREE.ACESFilmicToneMapping;
  activeRenderer.toneMappingExposure = 1.12;
  renderer = activeRenderer;
  canvasWrap.replaceChildren(activeRenderer.domElement);
  controls = new OrbitControls(camera, activeRenderer.domElement);
  controls.enableDamping = true;
  controls.dampingFactor = 0.08;
  controls.autoRotate = true;
  controls.autoRotateSpeed = 1.3;
  controls.minDistance = 70;
  controls.maxDistance = 1600;
  controls.target.set(0, 0, 0);

  const box = bounds;
  const size = box.getSize(new THREE.Vector3());
  const largestDimension = Math.max(size.x, size.y, size.z);
  camera.position.set(largestDimension * 1.1, largestDimension * 1.05, largestDimension * 1.35);
  camera.near = Math.max(largestDimension / 1000, 0.1);
  camera.far = largestDimension * 20;
  camera.updateProjectionMatrix();

  const render = () => {
    if (renderer !== activeRenderer) return;
    const width = canvasWrap.clientWidth;
    const height = canvasWrap.clientHeight;
    if (width && height) {
      activeRenderer.setSize(width, height, false);
      camera.aspect = width / height;
      camera.updateProjectionMatrix();
    }
    controls.update();
    activeRenderer.render(scene, camera);
    animationFrame = requestAnimationFrame(render);
  };
  resizeObserver = new ResizeObserver(() => {
    const width = canvasWrap.clientWidth;
    const height = canvasWrap.clientHeight;
    if (!width || !height) return;
    activeRenderer.setSize(width, height, false);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
  });
  resizeObserver.observe(canvasWrap);
  render();
}

function parseIgcMetadata(content) {
  const lines = content.split(/\r?\n/);
  let pilot = "";
  let flightDate = "";
  const fixes = [];

  for (const line of lines) {
    if (line.startsWith("H")) {
      const separator = line.indexOf(":");
      if (separator > 0 && !pilot && /(PLT|PILOT)/i.test(line.slice(0, separator))) {
        pilot = line.slice(separator + 1).trim();
      }
      const dateMatch = line.match(/^H[A-Z0-9]*DTE:?(\d{6,8})/i);
      if (dateMatch) {
        const digits = dateMatch[1];
        const day = Number(digits.slice(0, 2));
        const month = Number(digits.slice(2, 4));
        const year = digits.length === 8
          ? Number(digits.slice(4))
          : Number(digits.slice(4)) + (Number(digits.slice(4)) < 80 ? 2000 : 1900);
        const parsedDate = new Date(Date.UTC(year, month - 1, day));
        if (parsedDate.getUTCFullYear() === year && parsedDate.getUTCMonth() === month - 1 && parsedDate.getUTCDate() === day) {
          flightDate = `${String(month).padStart(2, "0")}/${String(day).padStart(2, "0")}/${year}`;
        }
      }
      continue;
    }
    if (!line.startsWith("B") || line.length < 35 || line[24] !== "A") continue;
    const latitude = Number(line.slice(7, 9)) + Number(line.slice(9, 14)) / 60000;
    const longitude = Number(line.slice(15, 18)) + Number(line.slice(18, 23)) / 60000;
    const time = Number(line.slice(1, 3)) * 3600 + Number(line.slice(3, 5)) * 60 + Number(line.slice(5, 7));
    if (![latitude, longitude, time].every(Number.isFinite)) continue;
    fixes.push({
      latitude: line[14] === "S" ? -latitude : latitude,
      longitude: line[23] === "W" ? -longitude : longitude,
      time,
    });
  }

  let flightSeconds = 0;
  if (fixes.length > 1) {
    let wraps = 0;
    for (let index = 1; index < fixes.length; index += 1) {
      if (fixes[index].time < fixes[index - 1].time && fixes[index - 1].time - fixes[index].time > 12 * 3600) {
        wraps += 1;
      }
    }
    flightSeconds = Math.max(0, wraps * 86400 + fixes.at(-1).time - fixes[0].time);
  }

  let distanceKm = 0;
  for (let index = 1; index < fixes.length; index += 1) {
    const previous = fixes[index - 1];
    const current = fixes[index];
    const radians = Math.PI / 180;
    const lat1 = previous.latitude * radians;
    const lat2 = current.latitude * radians;
    const latDiff = lat2 - lat1;
    const lonDiff = (current.longitude - previous.longitude) * radians;
    const haversine = Math.sin(latDiff / 2) ** 2
      + Math.cos(lat1) * Math.cos(lat2) * Math.sin(lonDiff / 2) ** 2;
    distanceKm += 6371.0088 * 2 * Math.atan2(Math.sqrt(haversine), Math.sqrt(1 - haversine));
  }

  return {
    pilot,
    date: flightDate,
    duration: `${String(Math.floor(flightSeconds / 3600)).padStart(2, "0")}:${String(Math.floor(flightSeconds % 3600 / 60)).padStart(2, "0")}`,
    distance: `${distanceKm.toFixed(1)} km`,
  };
}
