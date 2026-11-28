import { mount } from './viewer.js';

let teardown = null;   // the module is kept across chat switches: one live mount

export function init(container) {
    teardown?.();
    teardown = mount(container.querySelector('#vidavatar-sidebar') || container);
}
