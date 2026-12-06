/** Playback defaults from blender/capi.animations.json. */
export const CAPI_ANIMATIONS = {
  reposo: 'repeat',
  saludo: 'once',
  pensando: 'repeat',
  hablando: 'repeat',
  celebracion: 'once',
  escuchando: 'repeat',
  acierto: 'once',
  animando: 'once',
  explicando_l: 'once',
  explicando_r: 'once',
  tu_turno: 'once',
  despedida: 'once',
  six_seven: 'once',
} as const

export type Avatar3DAnimation = keyof typeof CAPI_ANIMATIONS
