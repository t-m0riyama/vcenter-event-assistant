import { useEffect, useId, useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react'
import { MainTabIcon, type MainTabId } from './main-tab-icons'

type MainTabItem = {
  readonly id: MainTabId
  readonly label: string
  readonly attention?: boolean
}

function TabLabel({ item }: { item: MainTabItem }) {
  return (
    <span className="tab-button__inner">
      <MainTabIcon tabId={item.id} />
      <span>{item.label}</span>
      {item.attention && (
        <span className="tab-attention-dot" title="要注意の項目があります">
          <span className="visually-hidden">（要注意あり）</span>
        </span>
      )}
    </span>
  )
}

export function MainTabNavigation({ items, activeTab, onSelect }: {
  items: readonly MainTabItem[]
  activeTab: MainTabId
  onSelect: (id: MainTabId) => void
}) {
  const trackRef = useRef<HTMLDivElement>(null)
  const menuRootRef = useRef<HTMLDivElement>(null)
  const triggerRef = useRef<HTMLButtonElement>(null)
  const menuRef = useRef<HTMLDivElement>(null)
  const menuId = useId()
  const [visibleCount, setVisibleCount] = useState(items.length)
  const [open, setOpen] = useState(false)

  useLayoutEffect(() => {
    const track = trackRef.current
    if (!track) return
    const buttons = [...track.querySelectorAll('button')]
    const measure = () => {
      const right = track.getBoundingClientRect().right
      const firstOverflowing = buttons.findIndex((button) => button.getBoundingClientRect().right > right)
      const count = firstOverflowing === -1 ? buttons.length : firstOverflowing
      if (buttons.slice(count).some((button) => button === document.activeElement)) {
        triggerRef.current?.focus()
      }
      setVisibleCount(count)
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(track)
    for (const button of buttons) observer.observe(button)
    return () => observer.disconnect()
  }, [items])

  useEffect(() => {
    if (!open) return
    menuRef.current?.querySelector('button')?.focus()
    const onPointerDown = (event: PointerEvent) => {
      if (!menuRootRef.current?.contains(event.target as Node)) setOpen(false)
    }
    document.addEventListener('pointerdown', onPointerDown)
    return () => document.removeEventListener('pointerdown', onPointerDown)
  }, [open])

  const closeAndFocusTrigger = () => {
    setOpen(false)
    triggerRef.current?.focus()
  }

  const onMenuKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    switch (event.key) {
      case 'Escape':
        event.preventDefault()
        closeAndFocusTrigger()
        break
      case 'Tab':
        closeAndFocusTrigger()
        break
      case 'ArrowDown':
      case 'ArrowUp':
      case 'Home':
      case 'End': {
        event.preventDefault()
        const buttons = [...event.currentTarget.querySelectorAll('button')]
        const current = buttons.findIndex((button) => button === document.activeElement)
        const step = event.key === 'ArrowDown' ? 1 : -1
        const next = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1
          : (current + step + buttons.length) % buttons.length
        buttons[next]?.focus()
        break
      }
    }
  }

  const hiddenActive = items.slice(visibleCount).find((item) => item.id === activeTab)

  return (
    <nav className="tabs" aria-label="メインタブ">
      <div className="tabs__track" ref={trackRef}>
        {items.map((item, index) => (
          <button
            key={item.id}
            type="button"
            className={activeTab === item.id ? 'tabs__tab active' : 'tabs__tab'}
            aria-current={activeTab === item.id ? 'page' : undefined}
            data-overflowed={index >= visibleCount || undefined}
            onClick={() => onSelect(item.id)}
          >
            <TabLabel item={item} />
          </button>
        ))}
      </div>
      <div
        className="tabs__menu"
        ref={menuRootRef}
        onBlur={(event) => {
          if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) setOpen(false)
        }}
      >
        <button
          ref={triggerRef}
          type="button"
          className={hiddenActive ? 'tabs__tab tabs__trigger active' : 'tabs__tab tabs__trigger'}
          aria-label={hiddenActive ? `タブを切り替え（現在: ${hiddenActive.label}）` : 'タブを切り替え'}
          aria-haspopup="menu"
          aria-expanded={open}
          aria-controls={open ? menuId : undefined}
          onClick={() => setOpen((previous) => !previous)}
          onKeyDown={(event) => {
            if (event.key === 'ArrowDown' && !open) {
              event.preventDefault()
              setOpen(true)
            }
          }}
        >
          <svg width="20" height="20" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true" focusable="false">
            <circle cx="4" cy="10" r="1.5" />
            <circle cx="10" cy="10" r="1.5" />
            <circle cx="16" cy="10" r="1.5" />
          </svg>
        </button>
        {open && (
          <div
            className="tabs__menu-panel"
            ref={menuRef}
            id={menuId}
            role="menu"
            aria-label="タブを切り替え"
            onKeyDown={onMenuKeyDown}
          >
            {items.map((item) => (
              <button
                key={item.id}
                type="button"
                role="menuitemradio"
                aria-checked={activeTab === item.id}
                tabIndex={-1}
                className="tabs__menu-item"
                onClick={() => {
                  closeAndFocusTrigger()
                  onSelect(item.id)
                }}
              >
                <TabLabel item={item} />
              </button>
            ))}
          </div>
        )}
      </div>
    </nav>
  )
}
