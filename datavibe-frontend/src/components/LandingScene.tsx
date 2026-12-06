/**
 * `LandingScene` — ambient R3F scene rendered behind the landing hero.
 *
 * Visual: a slowly drifting particle cloud + one floating wireframe
 * icosahedron in ember tint. Pure atmosphere — pointer-events disabled
 * upstream, never intercepts clicks. Lazy-loaded so three.js stays out
 * of the critical first-paint bundle.
 */

import { useMemo, useRef } from "react";
import { Canvas, useFrame } from "@react-three/fiber";
import type * as THREE from "three";

const PARTICLE_COUNT = 220;

function ParticleField() {
  const pointsRef = useRef<THREE.Points>(null);

  const positions = useMemo(() => {
    const arr = new Float32Array(PARTICLE_COUNT * 3);
    for (let i = 0; i < PARTICLE_COUNT; i++) {
      arr[i * 3] = (Math.random() - 0.5) * 22;
      arr[i * 3 + 1] = (Math.random() - 0.5) * 14;
      arr[i * 3 + 2] = (Math.random() - 0.5) * 10;
    }
    return arr;
  }, []);

  useFrame((state) => {
    const p = pointsRef.current;
    if (!p) return;
    const t = state.clock.elapsedTime;
    p.rotation.y = t * 0.018;
    p.rotation.x = Math.sin(t * 0.05) * 0.06;
  });

  return (
    <points ref={pointsRef}>
      <bufferGeometry>
        <bufferAttribute
          attach="attributes-position"
          count={positions.length / 3}
          array={positions}
          itemSize={3}
          args={[positions, 3]}
        />
      </bufferGeometry>
      <pointsMaterial
        size={0.028}
        color="#574E40"
        sizeAttenuation
        transparent
        opacity={0.55}
        depthWrite={false}
      />
    </points>
  );
}

function FloatingOrb() {
  const meshRef = useRef<THREE.Mesh>(null);
  useFrame((state) => {
    const m = meshRef.current;
    if (!m) return;
    const t = state.clock.elapsedTime;
    m.rotation.x = t * 0.16;
    m.rotation.y = t * 0.21;
    m.position.y = 1.1 + Math.sin(t * 0.45) * 0.28;
  });
  return (
    <mesh ref={meshRef} position={[3.6, 1.1, -1]}>
      <icosahedronGeometry args={[0.95, 1]} />
      <meshBasicMaterial color="#D9531C" wireframe transparent opacity={0.32} />
    </mesh>
  );
}

function FloatingShard() {
  const meshRef = useRef<THREE.Mesh>(null);
  useFrame((state) => {
    const m = meshRef.current;
    if (!m) return;
    const t = state.clock.elapsedTime;
    m.rotation.z = t * 0.08;
    m.rotation.y = t * 0.12;
    m.position.x = -3.8 + Math.cos(t * 0.3) * 0.2;
  });
  return (
    <mesh ref={meshRef} position={[-3.8, -1.4, -1.5]}>
      <torusGeometry args={[0.6, 0.012, 12, 64]} />
      <meshBasicMaterial color="#A89D8A" wireframe transparent opacity={0.4} />
    </mesh>
  );
}

export default function LandingScene() {
  return (
    <Canvas
      dpr={[1, 1.6]}
      gl={{ antialias: true, alpha: true, powerPreference: "low-power" }}
      camera={{ position: [0, 0, 8], fov: 52 }}
      style={{ pointerEvents: "none" }}
    >
      <ParticleField />
      <FloatingOrb />
      <FloatingShard />
    </Canvas>
  );
}
