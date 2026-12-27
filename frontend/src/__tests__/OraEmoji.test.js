import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import OraText from '../components/OraText.vue'
import OraPicker from '../components/OraPicker.vue'
import Mascot from '../components/Mascot.vue'
import { splitOra } from '../utils/oraEmoji'

describe('Ora emoji', () => {
  it('turns known codes into faces and leaves everything else as text', () => {
    expect(splitOra('好了 :ora-happy: 再看 :ora-nope: :ora:').map((p) => p.text ?? p.emoji.mood)).toEqual(
      ['好了 ', 'happy', ' 再看 ', ':ora-nope:', ' ', ''],
    )
    const wrapper = mount(OraText, { props: { text: '修好了 :ora-happy:' } })
    expect(wrapper.text()).toBe('修好了 好耶')
    expect(wrapper.find('[data-test="ora-emoji-happy"]').attributes('data-mood')).toBe('happy')
  })

  it('hands the picked code to whoever is writing', async () => {
    const wrapper = mount(OraPicker)
    await wrapper.find('[data-test="ora-pick-worried"]').trigger('click')
    expect(wrapper.emitted('pick')[0]).toEqual([':ora-worried:'])
  })

  it('shows a close-up face when small and wears the mood it is given', () => {
    const small = mount(Mascot, { props: { size: 22, mood: 'thinking' } })
    expect(small.attributes('data-face')).toBe('1')
    expect(small.classes()).toContain('mood-thinking')
    expect(mount(Mascot, { props: { size: 84, bust: true } }).attributes('data-face')).toBeUndefined()
  })
})
