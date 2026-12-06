// 已知问题：node --test 照常跑、报出来，但不算失败（todo）。QA_RT_SHOW_KNOWN=1 时当普通测试跑，看它为什么失败。
export const known = (why) => (process.env.QA_RT_SHOW_KNOWN ? {} : { todo: why });
