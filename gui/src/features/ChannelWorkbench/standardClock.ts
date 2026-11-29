export function standardResponseCount(speed:number, duration:number) {
  // 与服务端相同：对传入 JSON 的十进制值计算 ceil(车速 × 时长 × 350/27)，不先做浮点乘法。
  const decimal = (n:number) => {
    const [mantissa, exponent='0'] = n.toString().split('e')
    const [whole, fraction=''] = mantissa.split('.')
    const power = Number(exponent)-fraction.length
    return [BigInt(whole+fraction)*10n**BigInt(Math.max(power,0)), 10n**BigInt(Math.max(-power,0))]
  }
  const [s,sd] = decimal(speed), [t,td] = decimal(duration)
  const denominator = 27n*sd*td
  return 1+Math.max(1,Number((350n*s*t+denominator-1n)/denominator))
}
