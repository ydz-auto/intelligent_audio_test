/**
 * AI 主题描边渐变（components/common 页级通用件）。
 * 平台 AI 色（与顶栏灵犀Agent 同源，见 styles/index.css `.ai-discount-core`）：
 * 蓝 #4f7cff → 紫 #9145ee → 品红 #cd4bdb；用在 AI 图标的**描边**上而不是按钮底色，
 * 按钮保持中性底，只让图标呈现流动主题。全局挂载一次（app/providers.tsx），
 * 图标经 `.ai-icon-flow svg { stroke: url(#ai-flow-stroke) }` 引用本渐变。
 */
export function AiIconGradientDefs() {
  return (
    <svg aria-hidden='true' className='pointer-events-none absolute size-0'>
      <defs>
        <linearGradient id='ai-flow-stroke' x1='0%' y1='0%' x2='100%' y2='100%'>
          <stop offset='0%' stopColor='#4f7cff' />
          <stop offset='55%' stopColor='#9145ee' />
          <stop offset='100%' stopColor='#cd4bdb' />
          {/* 描边缓慢流动（SMIL）：区间来回扫，静态渐变即退化为品牌三段色 */}
          <animate
            attributeName='x1'
            values='0%;100%;0%'
            dur='6s'
            repeatCount='indefinite'
          />
          <animate
            attributeName='x2'
            values='100%;0%;100%'
            dur='6s'
            repeatCount='indefinite'
          />
        </linearGradient>
      </defs>
    </svg>
  )
}
