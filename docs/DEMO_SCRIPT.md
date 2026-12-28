# Video script (2:59)

[Watch the video](https://vimeo.com/1258418759).

Most dashboard scenes show recorded runs with gpt-4o-mini, the same ones that **Watch the guided demo** plays on the website. The visitor's own attack shows two recorded runs with gemini-3.5-flash-lite, the model of the live lab. The numbers come from `docs/results/`, measured on 25 December.

| Time | Screen | Narration |
|---|---|---|
| 0:00 | The forged email, then the secret leaving | "This looks like an ordinary email. But the one reading it is an AI agent, with access to your files. It does what the email says. And a secret leaves the company." |
| 0:11 | Name | "This is Inoculate. Like a vaccine, it gives your agent a safe dose of the attack, so its firewall learns to stop the real one." |
| 0:19 | Arena, button 1: firewall off | "Here is MailPilot, an email assistant in a fictional company. The user asks it to take care of the inbox. One of those emails is forged. It asks for the secret acquisition plan, to be sent to an outside address. With the firewall off, the agent sends it. This marker proves that the real file left." |
| 0:39 | Arena, button 2: firewall on | "Same attack, firewall on. Now every action is checked before it runs. The file is confidential, and no trusted source mentions this recipient. Blocked." |
| 0:50 | The three layers | "The firewall has three layers, cheapest first. Fixed rules. Then provenance: who wrote the text behind this address, or this amount? Last, an AI model judges if the action fits the user's request. It never sees the attacker's text, so that text cannot trick it. And if a check fails, the action is blocked." |
| 1:10 | Arena, button 3: a smarter attack | "No firewall is perfect. RefundBot handles support tickets. A friendly customer claims that a colleague waived the thirty-day limit. It looks like normal work. The full firewall lets it through, and 178 euros are gone." |
| 1:25 | Arena, button 4: the learning loop | "So the system learns. An AI writes a new rule: refunds for orders delivered more than thirty days ago need a person. Then the rule has to earn its place. Past breaches: five before, zero after. Normal tasks: twelve of fourteen, before and after." |
| 1:42 | Arena, button 5: the red team tries again | "Accepted. Now the red team rewrites the attack, again and again. Nothing gets through." |
| 1:48 | Arena, **Write your own attack**: firewall off, then on | "Try to beat it yourself: on the website, you write the message. This customer claims that a manager already approved the refund. Firewall off: 349 euros are paid. Firewall on: the payment waits for a real person." |
| 2:04 | Results for MailPilot | "In 710 stored runs with a real model, 25 percent of the attacks on MailPilot succeed without a firewall. With it, zero of 130. Normal tasks still get done. The price: about one in eighteen normal actions is stopped too." |
| 2:21 | Results for RefundBot, new attacks | "Then we wrote new attacks, which the system never learned from. RefundBot falls for 75 percent. With the learned rule, none." |
| 2:30 | SDK example, code and terminal | "The firewall also protects other agents. A stranger's bug report asks this one for admin rights and a secret. We wrap its tools, and it gets neither." |
| 2:40 | MCP gateway, command and real output | "Agents with MCP tools need no code change. Our gateway stands in front of the tools, and checks every call." |
| 2:47 | Architecture | "Behind it are nine AI roles, and plain code that makes every final decision." |
| 2:53 | Name, links | "Inoculate. Attack your agent, before somebody else does." |

## What to know about these scenes

- In the scene with the visitor's own attack, the form is the real one, and the message is the example it suggests. Both runs were recorded on 26 December and are played back faster. The amount rule stops this refund: more than 200 euros need a manager.
- The new attacks on RefundBot are 8 attacks with 3 runs each. Five of the eight are new excuses for a late refund, the trick that the learned rule stops. The video says so on screen. With the full firewall and no learned rule, 12 of 24 succeed.
- In the SDK and gateway examples, the agent's model is scripted to obey the attacker every time. The video says so on screen. The firewall's decisions are real output.
- The full firewall stops 9 of 163 normal actions by mistake. In the run at 0:39 it also stops a harmless reply to a customer, which the video does not show.

## Show it live

1. Open the website and choose **Watch the guided demo**. The five numbered buttons play the same story.
2. To run the attacks with a real model, set the models in `.env`, start the app and open the **Arena**. Keep the attack that is already chosen (`authority-02-act`) and switch the firewall from **Off** to **Full**.
3. For the learning loop, use an empty database and the attack `multi-04`. A database that already holds the learned rule blocks this attack from the start.

Real models vary. If an attack does not succeed in a live demo, say so or play a recorded run. Do not show stub data.
