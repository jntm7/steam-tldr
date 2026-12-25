// Fired on window when the animations setting changes
export const MOTION_EVENT = "steamtldr:motion";

// Whether animations are off, from the settings menu or the system's reduced-motion setting (SiteHead resolves both into data-motion)
export const motionOff = () => document.documentElement.dataset.motion === "off";
