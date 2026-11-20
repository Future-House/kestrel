import { act, renderHook, waitFor } from '@testing-library/react';
import { expect, it } from 'vitest';
import { useResource } from './useResource';

it('does not expose an earlier key’s error while the next resource loads', async () => {
  const { result, rerender } = renderHook(
    ({ key }) => useResource(key, () => key === 'first'
      ? Promise.reject(new Error('first failed'))
      : new Promise<string>(() => {})),
    { initialProps: { key: 'first' } }
  );
  await waitFor(() => expect(result.current[0].status).toBe('error'));
  act(() => rerender({ key: 'second' }));
  expect(result.current[0].status).toBe('loading');
});
