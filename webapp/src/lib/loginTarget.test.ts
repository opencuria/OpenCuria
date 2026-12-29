import { describe, expect, it } from 'vitest'
import { loginTarget } from './loginTarget'

describe('loginTarget', () => {
  it.each([
    ['/preview/k3x7?path=%2Ftodos', '/preview/k3x7?path=%2Ftodos'],
    ['/preview/k3x7-8000', '/preview/k3x7-8000'],
    ['/oauth/authorize?request=5b59fee6-ad52-40c1-a401-a86e4b61b1c0', null],
    ['/oauth/authorize?error=Unknown+app', null],
    ['/oauth/authorize', '/'],
    ['/oauth/authorize?request=x#frag', '/'],
    ['/oauth/authorize?\\evil', '/'],
    ['/invite/Ab-c_9', null],
    ['/invite/Ab-c_9?x=1', '/'],
    ['/invite/a/b', '/'],
    ['/invite/', '/'],
    ['/preview/k3x7-x', '/'],
    ['https://evil.example/oauth/authorize?request=x', '/'],
    ['//evil.example', '/'],
    ['/workspaces', '/'],
    [undefined, '/'],
    [['/preview/k3x7'], '/'],
  ])('returns %j to %j', (next, expected) => {
    expect(loginTarget(next)).toBe(expected ?? next)
  })
})
