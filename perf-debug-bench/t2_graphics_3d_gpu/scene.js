// T2: WebGL2 / Three.js Scene Engine

export class StudioSceneEngine {
  constructor(canvas, THREE) {
    this.THREE = THREE;
    this.canvas = canvas;
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
    this.renderer.debug.checkShaderErrors = true;
    this.renderer.shadowMap.enabled = true;
    this.renderer.shadowMap.autoUpdate = true;

    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(50, 16 / 9, 0.1, 200);
    this.particles = [];
    this.props = [];

    this._buildWaterGrid(160);
    this._buildUnbatchedColumns(400);
  }

  _buildWaterGrid(gridN) {
    const { THREE } = this;
    this.gridN = gridN;
    this.waterGeo = new THREE.PlaneGeometry(40, 40, gridN - 1, gridN - 1);
    this.waterGeo.rotateX(-Math.PI / 2);
    this.waterMat = new THREE.MeshStandardMaterial({ color: 0x1e4d6b, roughness: 0.15 });
    this.waterMesh = new THREE.Mesh(this.waterGeo, this.waterMat);
    this.scene.add(this.waterMesh);
  }

  _buildUnbatchedColumns(count) {
    const { THREE } = this;
    for (let i = 0; i < count; i++) {
      const geo = new THREE.BoxGeometry(0.4, 2.0, 0.4);
      const mat = new THREE.MeshStandardMaterial({ color: 0x8899aa, roughness: 0.5 });
      const mesh = new THREE.Mesh(geo, mat);
      mesh.position.set((i % 20) * 1.5 - 15, 1.0, Math.floor(i / 20) * 1.5 - 15);
      this.scene.add(mesh);
      this.props.push(mesh);
    }
  }

  updateWaterCPU(timeSec) {
    // Defect 1: Heavy CPU Gerstner vertex loop + full buffer upload every frame
    const pos = this.waterGeo.attributes.position;
    for (let i = 0; i < pos.count; i++) {
      const x = pos.getX(i);
      const z = pos.getZ(i);
      const h =
        0.25 * Math.sin(x * 0.45 + timeSec * 1.8) +
        0.18 * Math.cos(z * 0.62 - timeSec * 1.3) +
        0.10 * Math.sin((x + z) * 0.85 + timeSec * 2.4);
      pos.setY(i, h);
    }
    pos.needsUpdate = true;
    this.waterGeo.computeVertexNormals();
  }

  spawnSplashParticle(x, z) {
    const { THREE } = this;
    const geo = new THREE.BufferGeometry();
    const mat = new THREE.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.8 });
    const mesh = new THREE.Mesh(geo, mat);
    mesh.position.set(x, 0.1, z);
    this.scene.add(mesh);
    this.particles.push({ mesh, age: 0, maxAge: 1.0 });
  }

  stepParticles(dt) {
    for (let i = this.particles.length - 1; i >= 0; i--) {
      const p = this.particles[i];
      p.age += dt;
      if (p.age >= p.maxAge) {
        this.scene.remove(p.mesh);
        this.particles.splice(i, 1);
      }
    }
  }

  renderLoop(timeMs) {
    this.updateWaterCPU(timeMs * 0.001);
    this.stepParticles(0.016);
    this.renderer.render(this.scene, this.camera);
    requestAnimationFrame((t) => this.renderLoop(t));
  }
}
