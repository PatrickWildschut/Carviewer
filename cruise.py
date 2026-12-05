import pygame
import sys
import time
import math
import subprocess
import threading
import os
import json
from Carviewer_Arduino import *

# Variables
enabled = False

minSpeed = 30
maxSpeed = 150
desiredSpeed = minSpeed
desiredSpeedSet = False  # False until cruise control was used this session
holdSnapped = False  # the info button is held (long press)
holdAccel = False    # ... and the hold is accelerating the cruise control
holdBoost = False    # ... right now (button down, cruise on): the regulator is paused
holdSavedVoltage = 0.0
HOLD_BOOST_VOLTS = 0.5  # while holding: voltage from before the hold + this, constant
voltageIntervene = 0.008
alpha = 0.0001
MAX_VOLTAGE = 3.29

SPEED_HISTORY_SIZE = 3  # oldSpeed[0] = the speed 3 measurements ago
TREND_THRESHOLD = 0.07  # trend over 3 measurements vs the error

# Driver override: the driver presses the pedal harder than the cruise voltage -> regulator paused
PEDAL_OFFSET = 0.6  # pedal equivalent voltage = throttle in * 2 + this (same as when enabling)
OVERRIDE_HYSTERESIS = 0.05  # pause above currentVoltage + this, resume below currentVoltage
OVERRIDE_MIN_PEDAL_VOLTS = 1.5  # below this pedal equivalent cruise is never paused (throttle in 0.45 V)
OVERRIDE_SLOW_KMH = 1.0  # an override ends when the car is this far below the target
driverOverride = False

# After an override the voltage is lowered and held until the car is back at the target
COAST_END_KMH = 0.5
COAST_DROP_BASE = 0.2
COAST_DROP_PER_KMH = 0.1
COAST_MAX_SECONDS = 10
coast = False
coastEnd = 0.0
coastVoltage = 0.0

TARGET_REACHED_KMH = 0.5  # the desired speed counts as reached when the speed is this close
targetReached = False     # learned values only apply once the desired speed has been reached
lastTarget = -1

NEUTRAL_LOOPS = 5  # cruise is cancelled after this many loops without a matching gear
noGearLoops = 0
clutchWasPressed = False
wasEnabled = False

# Self-tuning of the cruise strength (two multipliers on voltageIntervene), kept in a file
LEARNED_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cruise_learned.json")
K_SLOW_START = 1.0  # strength when too slow (uphill)
K_FAST_START = 1.0  # strength when too fast (downhill)
TRAIN_START_KMH = 1.0       # an episode starts when the speed is this far from the target
TRAIN_END_KMH = 0.5         # ... and ends when it stays within this
TRAIN_CALM_SECONDS = 1.0    # ... for this long
TRAIN_SLOW_SECONDS = 5.0    # still off target after this long, without overshoot: react stronger
TRAIN_OVERSHOOT_KMH = 1.0   # went this far past the target on the other side: react weaker
TRAIN_UP = 1.05
TRAIN_DOWN = 0.95
K_MIN = 0.5
K_MAX = 10.0
TRAIN_BLOCK_SECONDS = 4.0   # no learning for this long after enabling / a target change / shifting
kSlow = K_SLOW_START
kFast = K_FAST_START
savedKSlow = K_SLOW_START
savedKFast = K_FAST_START
trEpisode = False
trNoLearn = False
trDir = 0  # +1: too slow, -1: too fast
trPeakOpp = 0.0
trLastDesired = -1
trLastLearn = 0.0
trCalmStart = 0.0
trBlockedUntil = 0.0

oldSpeed = [0] * SPEED_HISTORY_SIZE
currentVoltage = minimalVoltage
currentSpeed = 0

ledInterval = 0
buttonLed = True
oldButtonState = False

cruise_lock = threading.RLock()
idle = False

def cruise_control_screen(carplay):
    global enabled, oldSpeed, currentSpeed, desiredSpeed, currentVoltage, oldButtonState

    running = True
    clock = pygame.time.Clock()

    while running:
        throttle = int((currentVoltage - minimalVoltage) / 3.1 * 100)
        
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                running = False

            elif event.type == pygame.MOUSEBUTTONDOWN:
                x, y = event.pos

                # Enable/Disable Cruise Control
                if (WIDTH // 2 - S(100)) <= x <= (WIDTH // 2 + S(100)) and (HEIGHT - S(180)) <= y <= (HEIGHT - S(130)):
                    set_cruise_control_enabled(not enabled)
                elif (WIDTH // 2 - S(100)) <= x <= (WIDTH // 2 + S(100)) and (HEIGHT - S(120)) <= y <= (HEIGHT - S(70)):
                    # Current speed button
                    setDesiredSpeed(currentSpeed)

                # Speed control buttons
                if S(50) <= x <= S(140):
                    if S(400) <= y <= S(450):
                        setDesiredSpeed(desiredSpeed - 1)
                    elif S(460) <= y <= S(510):
                        delta_5 = desiredSpeed % 5
                        setDesiredSpeed(desiredSpeed - 5 + (5-delta_5 if delta_5 > 2 else -delta_5))

                if WIDTH - S(140) <= x <= WIDTH - S(50):
                    if S(400) <= y <= S(450):
                        setDesiredSpeed(desiredSpeed + 1)
                    elif S(460) <= y <= S(510):
                        delta_5 = desiredSpeed % 5
                        setDesiredSpeed(desiredSpeed + 5 + (5-delta_5 if delta_5 > 2 else -delta_5))

        screen.fill(BACKGROUND_COLOR)

        # Title
        title_text = font_large.render("Cruise Control" if carplay == None else "CarPlay Mode", True, TEXT_COLOR)
        screen.blit(title_text, (S(50), S(50)))

        # Throttle Circle
        throttle_label = font_small.render("Throttle", True, TEXT_COLOR)
        screen.blit(throttle_label, (S(50), S(150)))
        pygame.draw.circle(screen, TEXT_COLOR, (S(300), S(200)), S(100), S(3))
        pygame.draw.arc(screen, TEXT_COLOR, (S(200), S(100), S(200), S(200)),
                        3 * math.pi / 2 - (throttle / 100) * 2 * math.pi, 3 * math.pi / 2, S(10))
        throttle_text = font_large.render(str(throttle), True, TEXT_COLOR)
        screen.blit(throttle_text, (S(300) - throttle_text.get_width() / 2, S(200) - throttle_text.get_height() / 2))
        screen.blit(font_small.render("%", True, TEXT_COLOR), (S(325), S(190)))

        # Speed Circle
        speed_label = font_small.render("Speed", True, TEXT_COLOR)
        screen.blit(speed_label, (S(550), S(150)))
        pygame.draw.circle(screen, TEXT_COLOR, (S(800), S(200)), S(100), S(3))
        if currentSpeed > 105:
            speed_color = RED
        else:
            speed_color = TEXT_COLOR
        pygame.draw.arc(screen, speed_color, (S(700), S(100), S(200), S(200)),
                        3 * math.pi / 2 - (currentSpeed / 200) * 2 * math.pi, 3 * math.pi / 2, S(10))
        speed_text = font_large.render(str(int(currentSpeed)), True, speed_color)
        screen.blit(speed_text, (S(800) - speed_text.get_width() / 2, S(200) - speed_text.get_height() / 2))
        screen.blit(font_small.render("km/h", True, TEXT_COLOR), (S(775), S(225)))

        # Desired Speed Text below throttle and speed
        desired_speed_text = font_large.render(f"Desired: {int(desiredSpeed)} km/h", True, TEXT_COLOR)
        screen.blit(desired_speed_text, (WIDTH // 2 - desired_speed_text.get_width() // 2, S(330)))

        # Cruise Control toggle button
        cruise_control_rect = pygame.Rect(WIDTH // 2 - S(100), HEIGHT - S(180), S(200), S(50))
        pygame.draw.rect(screen, BUTTON_COLOR, cruise_control_rect)
        cruise_control_text = font_small.render("Disable Cruise" if enabled else "Enable Cruise", True, BUTTON_TEXT_COLOR)
        screen.blit(cruise_control_text, cruise_control_text.get_rect(center=cruise_control_rect.center))

        # Current speed button
        current_speed_rect = pygame.Rect(WIDTH // 2 - S(100), HEIGHT - S(120), S(200), S(50))
        pygame.draw.rect(screen, BUTTON_COLOR, current_speed_rect)
        current_speed_text = font_small.render("Current Speed", True, BUTTON_TEXT_COLOR)
        screen.blit(current_speed_text, current_speed_text.get_rect(center=current_speed_rect.center))

        # Vertical Speed Adjustment Buttons
        button_size = (S(90), S(50))

        # Left side (-5 and -1)
        left_buttons = [("-1", S(400)), ("-5", S(460))]
        for label, y in left_buttons:
            rect = pygame.Rect(S(50), y, *button_size)
            pygame.draw.rect(screen, BUTTON_COLOR, rect)
            text = font_small.render(label, True, BUTTON_TEXT_COLOR)
            screen.blit(text, text.get_rect(center=rect.center))

        # Right side (+1 and +5)
        right_buttons = [("+1", S(400)), ("+5", S(460))]
        for label, y in right_buttons:
            rect = pygame.Rect(WIDTH - S(140), y, *button_size)
            pygame.draw.rect(screen, BUTTON_COLOR, rect)
            text = font_small.render(label, True, BUTTON_TEXT_COLOR)
            screen.blit(text, text.get_rect(center=rect.center))


        if carplay == None:
            if not GetButtonPressed():
                reset()
                return # back to read.py

        else:
            # Carplay-cruise control mode
            #carviewer = find_window_by_title(i3, "Carviewer 98-RS-RV")
            if carplay.poll() == None:
                # Carplay still running

                # Only update on Press/Unpress
                currentButtonState = GetButtonPressed()
                if oldButtonState != currentButtonState:
                    #electron = find_window_by_title(i3, "Electron")

                    if currentButtonState:
                       pass
                        #carviewer.command("fullscreen enable")
                        #electron.command('move to scratchpad')
                    else:
                       pass
                        #electron.command('scratchpad show')
                        #electron.command("fullscreen enable")

                    oldButtonState = currentButtonState
            else:
                # Carplay terminated, exit Carplay-cruise control mode
                #carviewer.command("fullscreen enable")
                reset()
                return

        pygame.display.flip()
        clock.tick(30)

    pygame.quit()

def cruise_tick():
    # Runs on every frame in the background, whatever screen is shown
    global currentSpeed, holdSnapped, holdAccel, holdBoost, holdSavedVoltage, currentVoltage, wasEnabled
    global coast, coastVoltage

    with cruise_lock:
        oldSpeed.append(currentSpeed)
        oldSpeed.pop(0)
        currentSpeed = GetSpeed()

        click = GetInfoButtonCruiseClick()
        longTicks = GetInfoButtonLongPressed()

        if click == 1 and enabled:
            # single press turns cruise control off
            set_cruise_control_enabled(False)
        elif click == 2:
            if enabled:
                setDesiredSpeed(desiredSpeed - 1)
            elif desiredSpeedSet:
                # resume at the previous desired speed
                set_cruise_control_enabled(True)
        elif click == 3 and enabled:
            setDesiredSpeed(desiredSpeed + 1)

        # holding: while off, enables on the current speed; while on, the throttle is held at the
        # voltage from before the hold + 0.5 V, and on release the speed is kept and the voltage goes back
        if longTicks and not holdSnapped:
            holdSnapped = True
            if enabled:
                holdAccel = True
                # saved when the hold begins; during a coast that is the voltage from before the override
                holdSavedVoltage = coastVoltage if coast else currentVoltage
                coast = False
            else:
                set_cruise_control_enabled(True)  # the rest of this hold does nothing
                if enabled:
                    setDesiredSpeed(currentSpeed)

        if holdSnapped and not GetInfoButtonHeld():
            holdSnapped = False
            if holdAccel and enabled:
                setDesiredSpeed(currentSpeed)
                currentVoltage = holdSavedVoltage
            holdAccel = False

        holdBoost = holdAccel and enabled and holdSnapped
        if holdBoost:
            currentVoltage = min(holdSavedVoltage + HOLD_BOOST_VOLTS, MAX_VOLTAGE)

        if enabled:
            cruise_control()
        elif not idle:
            reset()

        # Cruise just got switched off (button, brake, neutral...): save the learned values
        if wasEnabled and not enabled:
            save_learned_values()
        wasEnabled = enabled

def cruise_loop():
    clock = pygame.time.Clock()
    while True:
        cruise_tick()
        clock.tick(30)

def start_cruise_thread():
    load_learned_values()
    threading.Thread(target=cruise_loop, daemon=True).start()

def can_enable_cruise():
    return not checkPedalsPressed() and GetGear() > 0 and GetSpeed() >= minSpeed

def set_cruise_control_enabled(enable):
    global enabled, currentVoltage, idle, driverOverride, coast, targetReached, noGearLoops, clutchWasPressed
    with cruise_lock:
        if enable:
            if not can_enable_cruise():
                return

            enabled = True
            idle = False
            # start at a throttle voltage based on the pedal input, kept between the limits
            currentVoltage = max(min(MAX_VOLTAGE, GetThrottle() * 2 + PEDAL_OFFSET), minimalVoltage)
            driverOverride = False
            coast = False
            targetReached = False
            noGearLoops = 0
            clutchWasPressed = False
            reset_training(TRAIN_BLOCK_SECONDS)

        else:
            reset()

def cruise_control():
    global enabled, ledInterval, buttonLed, currentVoltage
    global driverOverride, coast, coastEnd, coastVoltage, targetReached, lastTarget
    global noGearLoops, clutchWasPressed

    # Brake cancels cruise immediately
    if GetBrake():
        enabled = False
        return

    ledInterval += 1

    if ledInterval == 30:
        buttonLed = not buttonLed
        SetButtonLed(buttonLed)
        ledInterval = 0

    # Clutch: cruise stays on so you can shift. While the clutch is pressed the regulator is paused
    # and the throttle goes to the minimum; currentVoltage is kept, so after releasing the clutch
    # the throttle returns to it.
    if GetClutch():
        clutchWasPressed = True
        noGearLoops = 0
        reset_training(TRAIN_BLOCK_SECONDS)  # a shift is not a hill
        SetThrottle(minimalVoltage)
        SetRelays(True)
        return
    if clutchWasPressed:
        clutchWasPressed = False
        noGearLoops = 0  # the neutral check starts counting from the moment of release
        targetReached = False  # learned values only apply again once the desired speed is reached
        reset_training(TRAIN_BLOCK_SECONDS)

    # No gear detected (e.g. after shifting, or in neutral): no throttle. The regulator and the throttle
    # only resume once a gear is recognized. If that doesn't happen within a few loops in a row, the car
    # is in neutral and cruise control is switched off.
    if GetGear() <= 0:
        SetThrottle(minimalVoltage)  # currentVoltage is kept for when the gear is back
        SetRelays(True)
        noGearLoops += 1
        if noGearLoops >= NEUTRAL_LOOPS:
            enabled = False
            noGearLoops = 0
        return
    noGearLoops = 0

    # The driver pushes harder than the cruise voltage: pause the regulator (currentVoltage is frozen)
    # so it doesn't wind the voltage down while the car is sped up.
    pedalVolts = GetThrottle() * 2 + PEDAL_OFFSET
    wasOverride = driverOverride
    if (not driverOverride and pedalVolts >= OVERRIDE_MIN_PEDAL_VOLTS
            and pedalVolts > currentVoltage + OVERRIDE_HYSTERESIS
            and currentSpeed >= desiredSpeed - OVERRIDE_SLOW_KMH):
        driverOverride = True
    elif driverOverride and (pedalVolts < OVERRIDE_MIN_PEDAL_VOLTS or pedalVolts <= currentVoltage
                             or currentSpeed < desiredSpeed - OVERRIDE_SLOW_KMH):
        driverOverride = False

    # Override just ended while faster than the target: lower the voltage and hold it so the car
    # slows down by itself. The regulator would keep lowering the voltage on the way down and undershoot.
    if wasOverride and not driverOverride and currentSpeed > desiredSpeed + COAST_END_KMH:
        coast = True
        coastEnd = time.monotonic() + COAST_MAX_SECONDS
        coastVoltage = currentVoltage
        drop = COAST_DROP_BASE + COAST_DROP_PER_KMH * (currentSpeed - desiredSpeed)
        currentVoltage = max(coastVoltage - drop, minimalVoltage)
    if coast:
        if time.monotonic() > coastEnd:
            coast = False  # the regulator takes over from the current voltage
        elif driverOverride or currentSpeed <= desiredSpeed + COAST_END_KMH:
            coast = False
            currentVoltage = coastVoltage  # back to the voltage from before the override

    # The learned values only count once the desired speed has been reached (again after every new target)
    if desiredSpeed != lastTarget:
        lastTarget = desiredSpeed
        targetReached = False
    if not targetReached and abs(desiredSpeed - currentSpeed) <= TARGET_REACHED_KMH:
        targetReached = True

    if holdBoost or driverOverride or coast:
        reset_training(TRAIN_BLOCK_SECONDS)  # accelerating by hand is not a hill
    else:
        calculateNewVoltage()
        if targetReached:
            train_cruise()
        else:
            reset_training(TRAIN_BLOCK_SECONDS)  # still on the way to the target: nothing to learn yet

    SetThrottle(currentVoltage)
    SetRelays(True)

def checkPedalsPressed() -> bool:
    return GetClutch() or GetBrake()

def map_value(x, in_min, in_max, out_min, out_max):
    if x < in_min:
        return out_min
    elif x > in_max:
        return out_max

    return (x - in_min) * (out_max - out_min) / (in_max - in_min) + out_min

def calculateNewVoltage():
    global currentVoltage, desiredSpeed, voltageIntervene
    desiredDifference = desiredSpeed - currentSpeed
    deltaSpeed = oldSpeed[0] - currentSpeed

    # desiredDifference < 0: the car is too fast (kFast), > 0: too slow (kSlow).
    # The learned values only count once the desired speed has been reached, until then 1.0
    k = (kFast if desiredDifference < 0 else kSlow) if targetReached else 1.0
    step = voltageIntervene * k

    tooSlow = desiredDifference < 0
    tooFast = desiredDifference > 0

    if tooSlow:
        if deltaSpeed <= -desiredDifference * TREND_THRESHOLD:
            currentVoltage += desiredDifference * step
        else:
            currentVoltage -= desiredDifference * step
    elif tooFast:
        if deltaSpeed >= -desiredDifference * TREND_THRESHOLD:
            currentVoltage += desiredDifference * step
        else:
            currentVoltage -= desiredDifference * step

    currentVoltage = max(min(MAX_VOLTAGE, currentVoltage), minimalVoltage)

# ---- Self-tuning ------------------------------------------------------------------------
# An "episode" starts when the speed is more than 1 km/h from the target (a hill) and ends
# when it is back within 0.5 km/h for 1 s.
#  - off target for 5 s without having overshot: the reaction was too weak -> k x 1.05
#  - past the target on the other side by more than 1 km/h: too strong     -> k x 0.95
# The multiplier of the direction that was needed is changed (kSlow uphill, kFast downhill).
# Episodes where the voltage hit its minimum/maximum are never learned from (the car can't do
# more), nor episodes right after enabling, a new target or shifting.

def reset_training(blockSeconds):
    global trEpisode, trCalmStart, trBlockedUntil, trLastDesired
    trEpisode = False
    trCalmStart = 0.0
    trBlockedUntil = time.monotonic() + blockSeconds
    trLastDesired = desiredSpeed

def adjust_gain(direction, factor):
    global kSlow, kFast
    if direction > 0:
        kSlow = max(min(kSlow * factor, K_MAX), K_MIN)
    else:
        kFast = max(min(kFast * factor, K_MAX), K_MIN)

def load_learned_values():
    global kSlow, kFast, savedKSlow, savedKFast
    try:
        with open(LEARNED_FILE) as f:
            data = json.load(f)
        kSlow = max(min(float(data.get("kSlow", K_SLOW_START)), K_MAX), K_MIN)
        kFast = max(min(float(data.get("kFast", K_FAST_START)), K_MAX), K_MIN)
    except Exception:
        kSlow, kFast = K_SLOW_START, K_FAST_START
    savedKSlow, savedKFast = kSlow, kFast

# Called when cruise is switched off. Only writes when a value really changed.
def save_learned_values():
    global savedKSlow, savedKFast
    if abs(kSlow - savedKSlow) < 0.005 and abs(kFast - savedKFast) < 0.005:
        return
    try:
        with open(LEARNED_FILE, "w") as f:
            json.dump({"kSlow": kSlow, "kFast": kFast}, f)
        savedKSlow, savedKFast = kSlow, kFast
    except Exception as e:
        print(f"[Cruise] could not save learned values: {e}")

def train_cruise():
    global trEpisode, trNoLearn, trDir, trPeakOpp, trLastLearn, trCalmStart
    now = time.monotonic()

    # New target (button, hold): not a hill
    if desiredSpeed != trLastDesired:
        reset_training(TRAIN_BLOCK_SECONDS)
        return

    err = desiredSpeed - currentSpeed  # > 0: too slow

    if not trEpisode:
        if abs(err) > TRAIN_START_KMH:
            trEpisode = True
            trDir = 1 if err > 0 else -1
            trPeakOpp = 0.0
            trCalmStart = 0.0
            trLastLearn = now
            trNoLearn = now < trBlockedUntil
        return

    # The voltage is at its limit: the car can't do more, so learning from this is pointless
    if currentVoltage <= minimalVoltage + 0.001 or currentVoltage >= MAX_VOLTAGE - 0.001:
        trNoLearn = True

    same = err * trDir
    if same < 0 and -same > trPeakOpp:
        trPeakOpp = -same

    # Went past the target: the reaction was too strong
    if trPeakOpp > TRAIN_OVERSHOOT_KMH:
        if not trNoLearn:
            adjust_gain(trDir, TRAIN_DOWN)
        trEpisode = False
        return

    # Back on target for long enough: episode over
    if abs(err) < TRAIN_END_KMH:
        if trCalmStart == 0:
            trCalmStart = now
        elif now - trCalmStart >= TRAIN_CALM_SECONDS:
            trEpisode = False
        return
    trCalmStart = 0.0

    # Still off target: the reaction is too weak
    if not trNoLearn and now - trLastLearn >= TRAIN_SLOW_SECONDS:
        adjust_gain(trDir, TRAIN_UP)
        trLastLearn = now

def setDesiredSpeed(value):
    global desiredSpeed, desiredSpeedSet
    desiredSpeedSet = True
    desiredSpeed = max(min(value, maxSpeed), minSpeed)
    desiredSpeed = int(desiredSpeed) + 0.5

def reset():
    global enabled, currentVoltage, ledInterval, buttonLed, idle, holdBoost, driverOverride, coast
    with cruise_lock:
        holdBoost = False
        driverOverride = False
        coast = False
        SetRelays(False)
        SetThrottle(minimalVoltage)
        currentVoltage = minimalVoltage
        enabled = False
        idle = True
        ledInterval = 0
        buttonLed = True
        SetButtonLed(buttonLed)

if __name__ == "__main__":
    cruise_control_screen()
