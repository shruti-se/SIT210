import tkinter as tk
import RPi.GPIO as GPIO

# GPIO pin numbers
LIVING_ROOM = 17
BATHROOM = 27
CLOSET = 22

# GPIO setup
GPIO.setmode(GPIO.BCM)
GPIO.setup(LIVING_ROOM, GPIO.OUT)
GPIO.setup(BATHROOM, GPIO.OUT)
GPIO.setup(CLOSET, GPIO.OUT)

GPIO.output(LIVING_ROOM, GPIO.LOW)
GPIO.output(BATHROOM, GPIO.LOW)
GPIO.output(CLOSET, GPIO.LOW)


# Function to control LEDs
def select_room(room):
    # Turn all LEDs OFF
    GPIO.output(LIVING_ROOM, GPIO.LOW)
    GPIO.output(BATHROOM, GPIO.LOW)
    GPIO.output(CLOSET, GPIO.LOW)

    # Turn ON selected LED
    if room == "Living Room":
        GPIO.output(LIVING_ROOM, GPIO.HIGH)

    elif room == "Bathroom":
        GPIO.output(BATHROOM, GPIO.HIGH)

    elif room == "Closet":
        GPIO.output(CLOSET, GPIO.HIGH)


# Exit function
def exit_program():
    GPIO.output(LIVING_ROOM, GPIO.LOW)
    GPIO.output(BATHROOM, GPIO.LOW)
    GPIO.output(CLOSET, GPIO.LOW)

    GPIO.cleanup()
    root.destroy()


# Rounded button class
class RoundedButton(tk.Canvas):
    def __init__(self, parent, text, bg, fg, command,
                 width=250, height=55, radius=15, **kwargs):

        super().__init__(
            parent,
            width=width,
            height=height,
            bg=parent["bg"],
            highlightthickness=0,
            **kwargs
        )

        self.command = command
        self.bg_color = bg

        self.create_round_rectangle(
            2, 2,
            width - 2, height - 2,
            radius,
            fill=bg,
            outline=bg
        )

        self.create_text(
            width / 2,
            height / 2,
            text=text,
            fill=fg,
            font=("Arial", 14, "bold")
        )

        self.bind("<Button-1>", self.button_clicked)
        self.configure(cursor="hand2")

    def create_round_rectangle(self, x1, y1, x2, y2, radius, **kwargs):
        points = [
            x1 + radius, y1,
            x2 - radius, y1,
            x2, y1 + radius,
            x2, y2 - radius,
            x2 - radius, y2,
            x1 + radius, y2,
            x1, y2 - radius,
            x1, y1 + radius
        ]

        self.create_polygon(points, smooth=True, **kwargs)

    def button_clicked(self, event):
        self.command()


# Main window
root = tk.Tk()
root.title("Home Light Control")
root.geometry("450x500")
root.configure(bg="#F5E6CC")
root.resizable(False, False)


# Title
title = tk.Label(
    root,
    text="HOME LIGHT CONTROL",
    font=("Arial", 22, "bold"),
    bg="#F5E6CC",
    fg="black"
)

title.pack(pady=35)


# Living Room button
living_button = RoundedButton(
    root,
    text="Living Room",
    bg="yellow",
    fg="black",
    command=lambda: select_room("Living Room")
)

living_button.pack(pady=12)


# Bathroom button
bathroom_button = RoundedButton(
    root,
    text="Bathroom",
    bg="red",
    fg="white",
    command=lambda: select_room("Bathroom")
)

bathroom_button.pack(pady=12)


# Closet button
closet_button = RoundedButton(
    root,
    text="Closet",
    bg="green",
    fg="white",
    command=lambda: select_room("Closet")
)

closet_button.pack(pady=12)


# Exit button
exit_button = RoundedButton(
    root,
    text="EXIT",
    bg="black",
    fg="white",
    command=exit_program
)

exit_button.pack(pady=25)


# Start GUI
root.mainloop()