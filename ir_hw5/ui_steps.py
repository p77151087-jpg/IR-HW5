"""Shared navigation for a view that shows one step at a time."""

import streamlit as st


def _go_to_step(key, step):
    st.session_state[key] = step


def step_picker(labels, *, key):
    picker, previous, following = st.columns([3, 1, 1], vertical_alignment="bottom")
    step = picker.selectbox(
        f"目前步驟（共 {len(labels)} 步）", range(len(labels)),
        format_func=lambda index: f"{index + 1}. {labels[index]}",
        key=key,
    )
    previous.button(
        "上一步", width="stretch", disabled=step == 0,
        key=f"{key}-previous", on_click=_go_to_step, args=(key, step - 1),
    )
    following.button(
        "下一步", width="stretch", disabled=step == len(labels) - 1,
        key=f"{key}-next", on_click=_go_to_step, args=(key, step + 1),
    )
    return step
