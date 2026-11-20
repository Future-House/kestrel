import { act, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { LoadingBlock } from './Layout';

afterEach(() => vi.useRealTimers());

it('announces loading immediately but delays the visual placeholder', () => {
  vi.useFakeTimers();
  const { container } = render(<LoadingBlock label="runs" />);
  expect(screen.getByRole('status')).toHaveTextContent('Loading runs');
  expect(container.querySelectorAll('[data-slot="skeleton"]')).toHaveLength(0);
  act(() => vi.advanceTimersByTime(200));
  expect(container.querySelectorAll('[data-slot="skeleton"]')).toHaveLength(3);
});
