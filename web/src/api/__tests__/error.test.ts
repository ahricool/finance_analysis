import { describe, expect, it } from 'vitest';
import { attachParsedApiError, getParsedApiError, parseApiError } from '../error';

describe('service errors', () => {
  it('preserves the business message through the Axios interceptor', () => {
    const message = '未来收益率暂时不可用，请稍后重试';
    const error = Object.assign(new Error('Request failed with status code 503'), {
      response: { status: 503, data: { error: 'http_error', message, detail: null } },
    });
    attachParsedApiError(error);
    expect(getParsedApiError(error)).toMatchObject({
      category: 'http_error', status: 503, title: '服务暂时不可用', message,
    });
  });

  it.each([502, 503])('does not infer a proxy failure from HTTP %i alone', status => {
    const response = { status, statusText: 'Proxy Error', data: '<html>Proxy timeout</html>' };
    expect(parseApiError({ response })).toMatchObject({
      category: 'http_error', status, message: '请稍后重试。',
    });
  });

  it('keeps network diagnosis for explicit DNS errors', () => {
    const response = { status: 503, data: { message: 'Temporary failure in name resolution' } };
    expect(parseApiError({ response }).category).toBe('upstream_network');
  });

  it('does not mistake a data value for a status code', () => {
    const response = { status: 400, data: { message: '日期 20250301 不可用' } };
    expect(parseApiError({ response }).category).toBe('http_error');
  });
});
