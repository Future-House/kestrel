import * as React from 'react';
import { LoadErrorPanel } from './LoadErrorPanel';

interface State {
  error: unknown;
}

/** Last line of defence: a render error shows an explanation, never a blank screen. */
export class ErrorBoundary extends React.Component<{ children: React.ReactNode }, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: unknown): State {
    return { error };
  }

  render() {
    if (this.state.error !== null) return <LoadErrorPanel error={this.state.error} />;
    return this.props.children;
  }
}
