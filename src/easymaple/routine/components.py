"""A collection of classes used to execute a Routine."""

import math
import time
from contextlib import nullcontext
import cv2
from src.easymaple.common import config, settings, utils
from src.easymaple.common.vkeys import allow_keys, click, input_allowed, key_down, key_up, press
from src.easymaple.detection import buff_sequence


# Warning popups MapleStory shows when a buff key is pressed while the
# corresponding effect is still active. Press Esc to dismiss any of them
# (tpl 2 is the Buff Sequence dialog's header: that dialog gets 'Use
# Unapplied Buffs' clicked first, see dismiss_buff_active_popup).
BUFF_ACTIVE_POPUP_TEMPLATES = [
    utils.load_image('assets/buff_template.png', cv2.IMREAD_GRAYSCALE),
    utils.load_image('assets/buff_template_2.png', cv2.IMREAD_GRAYSCALE),
    utils.load_image('assets/buff_template_3.png', cv2.IMREAD_GRAYSCALE),
]


#################################
#       Routine Components      #
#################################
class Component:
    id = 'Routine Component'
    PRIMITIVES = {int, str, bool, float}

    def __init__(self, *args, **kwargs):
        if len(args) > 1:
            raise TypeError('Component superclass __init__ only accepts 1 (optional) argument: LOCALS')
        if len(kwargs) != 0:
            raise TypeError('Component superclass __init__ does not accept any keyword arguments')
        if len(args) == 0:
            self.kwargs = {}
        elif type(args[0]) != dict:
            raise TypeError("Component superclass __init__ only accepts arguments of type 'dict'.")
        else:
            self.kwargs = args[0].copy()
            self.kwargs.pop('__class__')
            self.kwargs.pop('self')

    @utils.run_if_enabled
    def execute(self):
        self.main()

    def main(self):
        pass

    def update(self, *args, **kwargs):
        """Updates this Component's constructor arguments with new arguments."""

        self.__class__(*args, **kwargs)     # Validate arguments before actually updating values
        self.__init__(*args, **kwargs)

    def info(self):
        """Returns a dictionary of useful information about this Component."""

        return {
            'name': self.__class__.__name__,
            'vars': self.kwargs.copy()
        }

    def encode(self):
        """Encodes an object using its ID and its __init__ arguments."""

        arr = [self.id]
        for key, value in self.kwargs.items():
            if key != 'id' and type(self.kwargs[key]) in Component.PRIMITIVES:
                arr.append(f'{key}={value}')
        return ', '.join(arr)

    def dismiss_buff_active_popup(self, threshold=0.9):
        """If a 'buff already active' / 'same potion still in effect' warning
        popup is currently on screen, press Esc to dismiss it. Silently no-op
        if no popup matches or the capture frame isn't available yet.

        The Buff Sequence dialog ("The following Buff Sequence buffs are
        currently not applied ... Please select the buff effect range") is
        answered with 'Use Unapplied Buffs' instead: Esc there means Cancel,
        and the missing buffs would stay off. Esc only if clicking fails.

        Also while a Q-World re-entry has paused the routine: see
        :func:`_popup_input`.
        """
        with _popup_input():
            gray = _capture_gray()
            if gray is None:
                return
            if _use_unapplied_buffs(gray):
                return
            gray = _capture_gray()
            if gray is None:
                return
            for idx, template in enumerate(BUFF_ACTIVE_POPUP_TEMPLATES):
                try:
                    result = cv2.matchTemplate(gray, template, cv2.TM_CCOEFF_NORMED)
                    score = float(result.max())
                except cv2.error:
                    continue
                if score >= threshold:
                    if not input_allowed():
                        print(f'[!] Buff-active popup tpl{idx} detected (score={score:.3f}), '
                              f'but the bot is paused: Esc not sent')
                        return
                    print(f'[~] Buff-active popup tpl{idx} detected (score={score:.3f}); pressing Esc')
                    press('esc', 1)
                    return


def _popup_input():
    """Let this thread's popup clicks/Esc through while a Q-World re-entry
    has paused the routine.

    Q-World pauses (config.enabled False) the moment it sees the lobby, which
    can fall between a buff key and its popup: vkeys then dropped every click
    and the Esc, and Q-World walked to the portal with the Buff Sequence
    dialog still open (2026-11-27). Q-World only drives the character once
    the bot thread has parked, i.e. after this handler returns, so the two
    never overlap. A user stop (F8, which also aborts Q-World) still wins.
    """
    qworld = getattr(config, 'qworld', None)
    if qworld is not None and getattr(qworld, 'active', False) and not qworld._aborted():
        return allow_keys()
    return nullcontext()


def _capture_gray():
    """The latest captured frame in grayscale, or None."""
    frame = getattr(config.capture, 'frame', None)
    if frame is None:
        return None
    try:
        return cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if len(frame.shape) == 3 else frame
    except cv2.error:
        return None


# Clicks on the Buff Sequence dialog before giving up (then Esc = Cancel).
# The game sometimes misses a click, so each retry holds the button down
# longer (the last hold repeats) until the dialog is gone.
BUFF_SEQUENCE_CLICKS = 6
BUFF_SEQUENCE_HOLDS_S = (0.1, 0.2, 0.3)
BUFF_SEQUENCE_CLOSE_WAIT_S = 0.6


def _use_unapplied_buffs(gray):
    """Click 'Use Unapplied Buffs' if the Buff Sequence dialog is in GRAY.
    True once the dialog is gone; False if it isn't there or won't close."""
    point, info = buff_sequence.find_unapplied_button(gray)
    if point is None:
        return False
    if getattr(config, 'lie_detector_session', None) is not None:
        # A Lie Detector game started while this buff was being pressed: the
        # solver owns the mouse, don't fight it for the cursor. Esc closes the
        # dialog; the next auto-buff retries.
        print("[~] Buff Sequence dialog during a Lie Detector game; Esc instead of clicking")
        return False
    if not input_allowed():
        # vkeys would drop the clicks silently: say so rather than log clicks
        # that never happen.
        print(f"[!] Buff Sequence dialog (prompt {info['prompt']:.2f}), but the bot is paused: "
              f"'Use Unapplied Buffs' not clicked")
        return False
    for attempt in range(1, BUFF_SEQUENCE_CLICKS + 1):
        # The retries take seconds: look again who the mouse belongs to.
        if getattr(config, 'lie_detector_session', None) is not None:
            print("[~] Lie Detector game started; Esc instead of more clicks")
            return False
        if _stopped_by_user():
            print("[!] Bot stopped; leaving the Buff Sequence dialog alone")
            return True
        window = getattr(config.capture, 'window', None) or {}
        screen = (window.get('left', 0) + point[0], window.get('top', 0) + point[1])
        hold = BUFF_SEQUENCE_HOLDS_S[min(attempt, len(BUFF_SEQUENCE_HOLDS_S)) - 1]
        top = 'hidden' if info['top'] is None or not info['lined_up'] else f"{info['top']:.2f}"
        print(f"[~] Buff Sequence dialog (prompt {info['prompt']:.2f}, top {top}); "
              f"clicking 'Use Unapplied Buffs' for {hold:.1f} s "
              f"(attempt {attempt}/{BUFF_SEQUENCE_CLICKS})")
        _click_screen(screen, hold=hold)
        time.sleep(BUFF_SEQUENCE_CLOSE_WAIT_S)
        gray = _capture_gray()
        point, info = buff_sequence.find_unapplied_button(gray)
        if point is None:
            return True
    print("[!] Buff Sequence dialog did not close after clicking; falling back to Esc")
    return False


def _stopped_by_user():
    """The bot was stopped with F8, also when that aborted a Q-World re-entry
    (allow_keys() would still let this thread's input through)."""
    if config.enabled:
        return False
    return not input_allowed() or bool(getattr(getattr(config, 'qworld', None), '_user_abort', False))


def _click_screen(position, hold=0.1):
    """Hover over POSITION (screen pixels) so the game registers the button,
    click it with the button held down for HOLD s, then put the cursor back
    where it was."""
    import win32api
    try:
        previous = win32api.GetCursorPos()
    except Exception:
        previous = None
    win32api.SetCursorPos((int(position[0]), int(position[1])))
    time.sleep(0.15)
    click((int(position[0]), int(position[1])), hold=hold)
    time.sleep(0.2)
    if previous is not None:
        win32api.SetCursorPos(previous)


class Point(Component):
    """Represents a location in a user-defined routine."""

    id = '*'

    def __init__(self, x, y, frequency=1, skip='False', adjust='False'):
        super().__init__(locals())
        self.x = float(x)
        self.y = float(y)
        self.location = (self.x, self.y)
        self.frequency = settings.validate_nonnegative_int(frequency)
        self.counter = int(settings.validate_boolean(skip))
        self.adjust = settings.validate_boolean(adjust)
        if not hasattr(self, 'commands'):       # Updating Point should not clear commands
            self.commands = []

    def main(self):
        """Executes the set of actions associated with this Point."""

        if self.counter == 0:
            move = config.bot.command_book['move']
            move(*self.location).execute()
            if self.adjust:
                adjust = config.bot.command_book.get('adjust')      # TODO: adjust using step('up')?
                adjust(*self.location).execute()
            for command in self.commands:
                command.execute()
        self._increment_counter()

    @utils.run_if_enabled
    def _increment_counter(self):
        """Increments this Point's counter, wrapping back to 0 at the upper bound."""

        self.counter = (self.counter + 1) % self.frequency

    def info(self):
        curr = super().info()
        curr['vars'].pop('location', None)
        curr['vars']['commands'] = ', '.join([c.id for c in self.commands])
        return curr

    def __str__(self):
        return f'  * {self.location}'


class Label(Component):
    id = '@'

    def __init__(self, label):
        super().__init__(locals())
        self.label = str(label)
        if self.label in config.routine.labels:
            raise ValueError
        self.links = set()
        self.index = None

    def set_index(self, i):
        self.index = i

    def encode(self):
        return '\n' + super().encode()

    def info(self):
        curr = super().info()
        curr['vars']['index'] = self.index
        return curr

    def __delete__(self, instance):
        del self.links
        config.routine.labels.pop(self.label)

    def __str__(self):
        return f'{self.label}:'


class Jump(Component):
    """Jumps to the given Label."""

    id = '>'

    def __init__(self, label, frequency=1, skip='False'):
        super().__init__(locals())
        self.label = str(label)
        self.frequency = settings.validate_nonnegative_int(frequency)
        self.counter = int(settings.validate_boolean(skip))
        self.link = None

    def main(self):
        if self.link is None:
            print(f"\n[!] Label '{self.label}' does not exist.")
        else:
            if self.counter == 0:
                config.routine.index = self.link.index
            self._increment_counter()

    @utils.run_if_enabled
    def _increment_counter(self):
        self.counter = (self.counter + 1) % self.frequency

    def bind(self):
        """
        Binds this Goto to its corresponding Label. If the Label's index changes, this Goto
        instance will automatically be able to access the updated value.
        :return:    Whether the binding was successful
        """

        if self.label in config.routine.labels:
            self.link = config.routine.labels[self.label]
            self.link.links.add(self)
            return True
        return False

    def __delete__(self, instance):
        if self.link is not None:
            self.link.links.remove(self)

    def __str__(self):
        return f'  > {self.label}'


class Setting(Component):
    """Changes the value of the given setting variable."""

    id = '$'

    def __init__(self, target, value):
        super().__init__(locals())
        self.key = str(target)
        if self.key not in settings.SETTING_VALIDATORS:
            raise ValueError(f"Setting '{target}' does not exist")
        self.value = settings.SETTING_VALIDATORS[self.key](value)

    def main(self):
        setattr(settings, self.key, self.value)

    def __str__(self):
        return f'  $ {self.key} = {self.value}'


SYMBOLS = {
    '*': Point,
    '@': Label,
    '>': Jump,
    '$': Setting
}


#############################
#       Shared Commands     #
#############################
class Command(Component):
    id = 'Command Superclass'

    def __init__(self, *args):
        super().__init__(*args)
        self.id = self.__class__.__name__

    def __str__(self):
        variables = self.__dict__
        result = '    ' + self.id
        if len(variables) - 1 > 0:
            result += ':'
        for key, value in variables.items():
            if key != 'id':
                result += f'\n        {key}={value}'
        return result


class Move(Command):
    """Moves to a given position using the shortest path based on the current Layout.
    This is a general implementation and can be overriden by the Move class in your command books"""

    def __init__(self, x, y, max_steps=15):
        super().__init__(locals())
        self.target = (float(x), float(y))
        self.max_steps = settings.validate_nonnegative_int(max_steps)
        self.prev_direction = ''

    def _new_direction(self, new):
        key_down(new)
        if self.prev_direction and self.prev_direction != new:
            key_up(self.prev_direction)
        self.prev_direction = new

    def main(self):
        counter = self.max_steps
        path = config.layout.shortest_path(config.player_pos, self.target)
        for i, point in enumerate(path):
            toggle = True
            self.prev_direction = ''
            local_error = utils.distance(config.player_pos, point)
            global_error = utils.distance(config.player_pos, self.target)
            while config.enabled and counter > 0 and \
                    local_error > settings.move_tolerance and \
                    global_error > settings.move_tolerance:
                if toggle:
                    d_x = point[0] - config.player_pos[0]
                    if abs(d_x) > settings.move_tolerance / math.sqrt(2):
                        if d_x < 0:
                            key = 'left'
                        else:
                            key = 'right'
                        self._new_direction(key)
                        step(key, point)
                        if settings.record_layout:
                            config.layout.add(*config.player_pos)
                        counter -= 1
                        if i < len(path) - 1:
                            time.sleep(0.15)
                else:
                    d_y = point[1] - config.player_pos[1]
                    if abs(d_y) > settings.move_tolerance / math.sqrt(2):
                        if d_y < 0:
                            key = 'up'
                        else:
                            key = 'down'
                        self._new_direction(key)
                        step(key, point)
                        if settings.record_layout:
                            config.layout.add(*config.player_pos)
                        counter -= 1
                        if i < len(path) - 1:
                            time.sleep(0.05)
                local_error = utils.distance(config.player_pos, point)
                global_error = utils.distance(config.player_pos, self.target)
                toggle = not toggle
            if self.prev_direction:
                key_up(self.prev_direction)


class Adjust(Command):
    """Fine-tunes player position using small movements."""

    def __init__(self, x, y, max_steps=5):
        super().__init__(locals())
        self.target = (float(x), float(y))
        self.max_steps = settings.validate_nonnegative_int(max_steps)


def step(direction, target):
    """
    The default 'step' function. If not overridden, immediately stops the bot.
    :param direction:   The direction in which to move.
    :param target:      The target location to step towards.
    :return:            None
    """

    print("\n[!] Function 'step' not implemented in current command book, aborting process.")
    config.enabled = False


class Wait(Command):
    """Waits for a set amount of time."""

    def __init__(self, duration):
        super().__init__(locals())
        self.duration = float(duration)

    def main(self):
        time.sleep(self.duration)


class Walk(Command):
    """Walks in the given direction for a set amount of time."""

    def __init__(self, direction, duration):
        super().__init__(locals())
        self.direction = settings.validate_horizontal_arrows(direction)
        self.duration = float(duration)

    def main(self):
        key_down(self.direction)
        time.sleep(self.duration)
        key_up(self.direction)
        time.sleep(0.05)


class Fall(Command):
    """
    Performs a down-jump and then free-falls until the player exceeds a given distance
    from their starting position.
    """

    def __init__(self, distance=settings.move_tolerance / 2):
        super().__init__(locals())
        self.distance = float(distance)

    def main(self):
        start = config.player_pos
        key_down('down')
        time.sleep(0.05)
        if config.stage_fright and utils.bernoulli(0.5):
            time.sleep(utils.rand_float(0.2, 0.4))
        counter = 6
        while config.enabled and \
                counter > 0 and \
                utils.distance(start, config.player_pos) < self.distance:
            press('space', 1, down_time=0.1)
            counter -= 1
        key_up('down')
        time.sleep(0.05)


class Buff(Command):
    """Undefined 'buff' command for the default command book."""

    def main(self):
        print("\n[!] 'Buff' command not implemented in current command book, aborting process.")
        config.enabled = False



