import { describe, expect, it } from 'vitest';
import { fmtCi, fmtEffect, fmtP, fmtTraceValue, fmtValue, shortHash } from './format';

describe('format', () => {
  it('formats values like report.md', () => {
    expect(fmtValue(0.91666)).toBe('0.917');
    expect(fmtValue(1)).toBe('1');
    expect(fmtValue(0)).toBe('0');
    expect(fmtValue(0.000146123)).toBe('0.000146');
    expect(fmtValue(-0.5)).toBe('\u22120.5');
  });
  it('rounds trace readings to two significant digits', () => {
    expect(fmtTraceValue(0)).toBe('0');
    expect(fmtTraceValue(0.12345)).toBe('0.12');
    expect(fmtTraceValue(0.0012345)).toBe('1.2e\u22123');
    expect(fmtTraceValue(123_456)).toBe('1.2e5');
  });
  it('signs effects and CIs', () => {
    expect(fmtEffect(-0.333)).toBe('\u22120.33');
    expect(fmtEffect(0.2)).toBe('+0.20');
    expect(fmtEffect(-0.001)).toBe('0.00');
    expect(fmtCi([-0.67, 0])).toBe('[\u22120.67, 0.00]');
  });
  it('formats p-values and hashes', () => {
    expect(fmtP(0.5)).toBe('0.5');
    expect(fmtP(0.0001)).toBe('<0.001');
    expect(shortHash('sha256:0123456789abcdef0123', 8)).toBe('sha256:01234567…');
  });
});
