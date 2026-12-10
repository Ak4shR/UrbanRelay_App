import { Component, type ReactNode } from "react";

/** Keeps the dashboard usable when the 3D map cannot start (no WebGL, blocked tiles). */
export default class ErrorBoundary extends Component<{ children: ReactNode; fallback: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch(error: unknown) {
    console.warn("Map failed to start:", error);
  }

  render() {
    return this.state.failed ? this.props.fallback : this.props.children;
  }
}
