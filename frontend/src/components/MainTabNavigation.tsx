import { useEffect, useId, useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react'
import { MainTabIcon, type MainTabId, type TabRowId } from './main-tab-icons'

type MainTabItem = {
  readonly id: TabRowId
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
  onSelect: (id: TabRowId) => void
}) {
  const trackRef = useRef<HTMLDivElement>(null)
  const menuRootRef = useRef<HTMLDivElement>(null)
  const triggerRef = useRef<HTMLButtonElement>(null)
  const menuRef = useRef<HTMLDivElement>(null)
  const menuId = useId()
  const [visibleCount, setVisibleCount] = useState(items.length)
  const [openAt, setOpenAt] = useState<'first' | 'last' | null>(null)
  const open = openAt !== null
  // タブの DOM は ID をキーに再利用される。ラベルや強調表示による幅の変化は ResizeObserver が検出する。
  const tabOrder = items.map((item) => item.id).join(',')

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
  }, [tabOrder])

  useEffect(() => {
    if (!openAt) return
    menuRef.current?.querySelector<HTMLButtonElement>(openAt === 'first' ? 'button' : 'button:last-child')?.focus()
    const onPointerDown = (event: PointerEvent) => {
      if (!menuRootRef.current?.contains(event.target as Node)) setOpenAt(null)
    }
    document.addEventListener('pointerdown', onPointerDown)
    return () => document.removeEventListener('pointerdown', onPointerDown)
  }, [openAt])

  const closeAndFocusTrigger = () => {
    setOpenAt(null)
    triggerRef.current?.focus()
  }

  const onMenuKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.nativeEvent.isComposing) return
    if (event.key === 'Escape' || event.key === 'Tab') {
      if (event.key === 'Escape') event.preventDefault()
      closeAndFocusTrigger()
      return
    }

    const buttons = [...event.currentTarget.querySelectorAll('button')]
    const current = buttons.findIndex((button) => button === document.activeElement)
    let next: number
    switch (event.key) {
      case 'ArrowDown':
        next = (current + 1) % buttons.length
        break
      case 'ArrowUp':
        next = current <= 0 ? buttons.length - 1 : current - 1
        break
      case 'Home':
        next = 0
        break
      case 'End':
        next = buttons.length - 1
        break
      default: {
        if (event.key.length !== 1 || event.key === ' ' || event.ctrlKey || event.altKey || event.metaKey) return
        const prefix = event.key.toLocaleLowerCase()
        const searchOrder = [...items.slice(current + 1), ...items.slice(0, current + 1)]
        const match = searchOrder.find((item) => item.label.toLocaleLowerCase().startsWith(prefix))
        if (!match) return
        next = items.indexOf(match)
      }
    }
    event.preventDefault()
    buttons[next]?.focus()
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
          if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) setOpenAt(null)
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
          onClick={() => setOpenAt((previous) => previous ? null : 'first')}
          onKeyDown={(event) => {
            if (!open && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
              event.preventDefault()
              setOpenAt(event.key === 'ArrowUp' ? 'last' : 'first')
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
